"""Исправления UI/JS/доступности по отзывам персон 2026-12-19.

Проверяем:
- `/setup`: при ошибке есть сводка `#form-errors` с `role="alert"` и `tabindex="-1"`
  (фокус переводит forms.js), на обычном GET сводки нет; форма `novalidate`,
  радио ограничений на месте;
- пикер продуктов: поиск и счётчик есть на `/start` и `/setup`, а CSS `[hidden]`
  реально скрывает строки продуктов (раньше display:flex перекрывал hidden);
- `forms.js`: защита `assignMemberId` от строк кладовой без полей участника,
  очистка ограничений при выборе «Едим всё», JS-флаг has-js и скрытие кнопок
  «Сохранить» в покупках только при работающем JS, увеличенный шрифт кнопки;
- синтаксис и ключевая логика `forms.js` выполняются в Node, если он доступен.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.session import session_scope
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient

ROOT = Path(__file__).resolve().parents[1]
FORMS_JS = ROOT / "app" / "web" / "static" / "forms.js"
STYLES_CSS = ROOT / "app" / "web" / "static" / "styles.css"
Fields = dict[str, str | list[str]]


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    values = dict(DEFAULTS)
    for key in ("db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir", "seed_dir",
                "source_checks_dir"):
        values[key] = str(tmp_path / ("web.db" if key == "db_path" else key))
    settings = Settings(values=values)
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    monkeypatch.setattr(pages, "load_settings", lambda: settings)
    monkeypatch.setattr(main, "setup_native_libs", lambda settings: None)
    with TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as http:
        assert http.get("/start").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def test_setup_error_has_focusable_alert_summary(client: TestClient) -> None:
    """Ошибка `/setup` — сводка с id/tabindex, как на `/start`, чтобы фокус ушёл на неё."""
    response = post(client, "/setup", {
        "version": "0",
        "member_id": ["m1"],
        "member_label": [""],
        "member_kcal": ["1900"],
        "restrictions_answer": "none",
        "tools_answer": "none",
        "no_repeat_days": "4",
    })
    assert response.status_code == 400
    body = response.text
    assert (
        'id="form-errors" tabindex="-1" role="alert" aria-labelledby="form-errors-title"'
        in body
    )
    assert 'id="form-errors-title"' in body
    assert "Проверьте поля формы: отмечено " in body
    assert 'id="err-member_label-0"' in body


def test_setup_form_has_novalidate_radios_and_no_error_summary_on_get(client: TestClient) -> None:
    page = client.get("/setup")
    assert page.status_code == 200
    body = page.text
    assert '<form method="post" action="/setup" novalidate>' in body
    assert 'name="restrictions_answer" value="none"' in body
    assert 'name="restrictions_answer" value="specified"' in body
    assert 'id="form-errors"' not in body


def test_ingredient_picker_search_markup_present_on_start_and_setup(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        CatalogService(session).add_ingredient(make_ingredient(
            id=1, name="Молоко 1%", composition_reviewed=True,
        ))
    for path in ("/start", "/setup"):
        body = client.get(path).text
        assert 'data-ingredient-filter="excluded_ingredient_ids"' in body
        assert 'data-ingredient-options="excluded_ingredient_ids"' in body
        assert 'data-ingredient-count="excluded_ingredient_ids" data-total="1"' in body
        assert '<label data-ingredient-option data-search="молоко 1%">' in body
        assert "Показано 1 из 1" in body


def test_ingredient_filter_css_and_js_contract() -> None:
    css = STYLES_CSS.read_text(encoding="utf-8")
    script = FORMS_JS.read_text(encoding="utf-8")
    # Причина бага: .preference-options label { display: flex } перекрывал hidden;
    # глобальное правило [hidden] возвращает скрытие отфильтрованных строк.
    assert "[hidden] { display: none !important; }" in css
    assert ".preference-options label { display: flex;" in css
    assert "option.hidden = !match;" in script
    assert 'input.matches("[data-ingredient-filter]")' in script


def test_shopping_save_buttons_hidden_only_with_js_and_font_size_raised() -> None:
    css = STYLES_CSS.read_text(encoding="utf-8")
    script = FORMS_JS.read_text(encoding="utf-8")
    assert 'document.documentElement.classList.add("has-js")' in script
    assert ".has-js .shopping-check .shopping-save { display: none; }" in css
    rule = re.search(r"\.shopping-check button \{[^}]*\}", css)
    assert rule is not None
    assert "font-size: .9rem;" in rule.group(0)


def test_forms_js_has_member_guard_and_restrictions_clearing() -> None:
    script = FORMS_JS.read_text(encoding="utf-8")
    assert "if (!id || !label || !kcal) return;" in script
    assert "function clearRestrictionsForNone" in script
    assert 'input.name === "restrictions_answer" && input.value === "none"' in script
    assert "function focusMainAfterNavigation" in script
    assert '[aria-invalid="true"]' in script


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js недоступен")
    return node


def test_forms_js_syntax_with_node() -> None:
    result = subprocess.run(
        [_node(), "--check", str(FORMS_JS)],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr


_NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");
const source = fs.readFileSync(process.argv[2], "utf8");
const noop = () => {};
let queryImpl = () => null;
let getElementByIdImpl = () => null;
const submitListeners = [];
const pageshowListeners = [];
const bodyClasses = new Set();
const document = {
  documentElement: { classList: { add: noop } },
  body: {
    classList: {
      add: (name) => bodyClasses.add(name),
      remove: (name) => bodyClasses.delete(name),
    },
  },
  readyState: "complete",
  activeElement: null,
  addEventListener: (type, handler) => {
    if (type === "submit") submitListeners.push(handler);
  },
  querySelector: (selector) => queryImpl(selector),
  querySelectorAll: () => [],
  getElementById: (id) => getElementByIdImpl(id),
};
const window = {
  addEventListener: (type, handler) => {
    if (type === "pageshow") pageshowListeners.push(handler);
  },
  matchMedia: () => ({ matches: false, addEventListener: noop }),
};
const sessionStorage = {
  getItem: () => null,
  setItem: noop,
  removeItem: noop,
};
const context = vm.createContext({
  document, window, sessionStorage, console,
  HTMLInputElement: function HTMLInputElement() {},
});
vm.runInContext(source, context, { filename: "forms.js" });

// Строка кладовой /shopping (.member-row без member_label/kcal/id) не роняет submit.
assert.doesNotThrow(() => context.assignMemberId({ querySelector: () => null }));

// Поиск продуктов скрывает несовпавшие строки и обновляет счётчик.
const options = [
  { dataset: { search: "молоко 1%" }, textContent: "Молоко 1%", hidden: false },
  { dataset: { search: "миндаль нарезанный" }, textContent: "Миндаль нарезанный", hidden: false },
];
const counter = { dataset: { total: "2" }, textContent: "" };
const container = {
  querySelectorAll(selector) {
    return selector === "[data-ingredient-option]" ? options : [];
  },
};
const pickerForm = {
  querySelector(selector) {
    if (selector.includes("data-ingredient-options")) return container;
    if (selector.includes("data-ingredient-count")) return counter;
    return null;
  },
  querySelectorAll() { return []; },
};
const filterInput = {
  form: pickerForm,
  dataset: { ingredientFilter: "excluded_ingredient_ids" },
  value: "молок",
};
context.filterIngredients(filterInput);
assert.strictEqual(options[0].hidden, false);
assert.strictEqual(options[1].hidden, true);
assert.strictEqual(counter.textContent, "Показано 1 из 2");
filterInput.value = "";
context.filterIngredients(filterInput);
assert.strictEqual(options[1].hidden, false);
assert.strictEqual(counter.textContent, "Показано 2 из 2");

// «Едим всё» очищает аллергены, диету и отмеченные продукты.
const fields = {
  allergen_exclusions: { value: "молоко" },
  diet: { value: "вегетарианская" },
};
const checks = [{ checked: true }, { checked: true }];
const restrictionForm = {
  querySelector(selector) {
    const match = /^\[name="(.+)"\]$/.exec(selector);
    return match ? fields[match[1]] || null : null;
  },
  querySelectorAll(selector) {
    return selector.includes("excluded_ingredient_ids") ? checks : [];
  },
};
context.clearRestrictionsForNone(restrictionForm);
assert.strictEqual(fields.allergen_exclusions.value, "");
assert.strictEqual(fields.diet.value, "");
assert.ok(checks.every((input) => !input.checked));

// Фокус на ошибке: #form-errors, иначе первое поле с aria-invalid.
let focused = null;
const invalid = { focus(opts) { focused = opts; } };
queryImpl = (selector) => (selector === '[aria-invalid="true"]' ? invalid : null);
context.focusErrorTarget();
assert.strictEqual(focused.preventScroll, false);

// Оверлей расчёта: показывается на валидной форме /start и action=generate на /survey,
// скрыт при невалидных полях и других действиях анкеты; сбрасывается по pageshow.
const overlay = { hidden: true };
getElementByIdImpl = (id) => (id === "generation-overlay" ? overlay : null);
const makeButton = (attrs) => ({
  attrs: { ...attrs },
  matches(selector) {
    return selector === "[data-generating-submit]" && "data-generating-submit" in this.attrs;
  },
  setAttribute(name, value) { this.attrs[name] = value; },
  removeAttribute(name) { delete this.attrs[name]; },
  classList: { add: noop, remove: noop },
});
const makeForm = (generating, valid = true) => ({
  generating,
  valid,
  querySelectorAll: () => [],
  querySelector: () => null,
  matches(selector) { return selector === "[data-generating-form]" && this.generating; },
  checkValidity() { return this.valid; },
});
const submitEvent = (form, submitter) => ({
  target: form,
  submitter,
  defaultPrevented: false,
  preventDefault() { this.defaultPrevented = true; },
});

const generateButton = makeButton({ "data-generating-submit": "", name: "action", value: "generate" });
const startForm = makeForm(true, true);
submitListeners.forEach((fn) => fn(submitEvent(startForm, generateButton)));
assert.strictEqual(overlay.hidden, false);
assert.strictEqual(generateButton.attrs["aria-disabled"], "true");
assert.ok(bodyClasses.has("is-generating-menu"));
const repeat = submitEvent(startForm, generateButton);
submitListeners.forEach((fn) => fn(repeat));
assert.strictEqual(repeat.defaultPrevented, true);
pageshowListeners.forEach((fn) => fn({ persisted: true }));
assert.strictEqual(overlay.hidden, true);
assert.strictEqual(generateButton.attrs["aria-disabled"], undefined);
assert.ok(!bodyClasses.has("is-generating-menu"));

const invalidForm = makeForm(true, false);
submitListeners.forEach((fn) => fn(submitEvent(invalidForm, generateButton)));
assert.strictEqual(overlay.hidden, true);

const backButton = makeButton({ name: "action", value: "back" });
submitListeners.forEach((fn) => fn(submitEvent(makeForm(false), generateButton)));
assert.strictEqual(overlay.hidden, true);
submitListeners.forEach((fn) => fn(submitEvent(makeForm(true), backButton)));
assert.strictEqual(overlay.hidden, true);
"""


def test_forms_js_logic_in_node(tmp_path: Path) -> None:
    node = _node()
    script = tmp_path / "check_forms.js"
    script.write_text(_NODE_HARNESS, encoding="utf-8")
    result = subprocess.run(
        [node, str(script), str(FORMS_JS)],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"


def test_stores_page_has_labeled_json_field_and_matching_button_hint(client: TestClient) -> None:
    """Поле ручного ввода точки подписано, подсказка называет реальную кнопку."""
    response = client.get("/stores")
    assert response.status_code == 200
    body = response.text
    assert '<label for="store-document">' in body
    assert '<textarea id="store-document" name="document"' in body
    assert "кнопкой «Найти магазины»" in body
    assert "Найти через MCP" not in body


def test_start_has_no_technical_wording_about_repeats_and_snacks(client: TestClient) -> None:
    """Подсказки /start — бытовым языком, без «окна запрета» и «порций × 2»."""
    response = client.get("/start")
    assert response.status_code == 200
    body = response.text
    assert "окно запрета повторов" not in body
    assert "порций × 2" not in body
    assert "основные приёмы делят остаток" not in body


def test_error_page_offers_safe_same_origin_back_link(client: TestClient) -> None:
    """На ошибке есть возврат к форме того же origin; чужой Referer игнорируется."""
    same = client.get(
        "/unknown-route", headers={"Referer": "http://127.0.0.1/plan?id=7"},
        follow_redirects=False,
    )
    assert same.status_code == 404
    assert '<a class="btn secondary" href="/plan?id=7">← Вернуться назад</a>' in same.text
    evil = client.get(
        "/unknown-route", headers={"Referer": "https://evil.example/plan?id=7"},
        follow_redirects=False,
    )
    assert "← Вернуться назад" not in evil.text
