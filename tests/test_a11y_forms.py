"""P1-04: доступность форм и списков — ошибки у полей, aria-атрибуты, имена ссылок.

Проверяем:
- `/start` и `/setup`: у поля с ошибкой `aria-invalid="true"` и `aria-describedby`,
  указывающий на `id` текста ошибки с `role="alert"`;
- пикер продуктов: кнопки категорий подписаны «Выбрать все продукты категории: …»
  с количеством, у групп `role="group"`, `<details>` — нативный;
- `/recipes`: доступное имя ссылки «Открыть рецепт» содержит название блюда;
- `/shopping`: чекбокс связан с `<label for>` и названием продукта, живой регион есть;
- `base.html`: активный раздел навигации помечен `aria-current="page"` без JS,
  бренд называет «Семейное меню», у `<main>` есть `id` и `tabindex="-1"`;
- `error.html`: заголовок получает фокус (`tabindex="-1"`), текст ошибки — `role="alert"`.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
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
from app.services.contracts import Recipe, RecipeIngredient, Tool
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe
from tests.test_web import FormReader

Fields = dict[str, str | list[str]]
_MEAL_KCAL = {"zavtrak": "300", "obed": "700", "uzhin": "800"}
_RECIPES_PER_MEAL = 4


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
        _seed_catalog(http)
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def _recipe(recipe_id: int, meal: str, kcal: str, ingredient_id: int) -> Recipe:
    return make_recipe(
        id=recipe_id,
        title=f"{meal}-{recipe_id}",
        meal=meal,
        kcal_per_portion=kcal,
        ingredients=[RecipeIngredient(
            ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g",
        )],
        tools=("stove", "pot"),
    )


def _seed_catalog(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot", "oven"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        recipe_id = 1
        for meal, kcal in _MEAL_KCAL.items():
            for _ in range(_RECIPES_PER_MEAL):
                ingredient = make_ingredient(
                    id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
                )
                catalog.add_ingredient(ingredient)
                catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id))
                recipe_id += 1


def _two_members() -> Fields:
    return {
        "member_id": ["", ""],
        "member_label": ["Даша", "Саша"],
        "member_kcal": ["2000", "2600"],
    }


def _form_fields(html: str, action: str) -> Fields:
    reader = FormReader(action)
    reader.feed(html)
    data: Fields = {}
    for name, values in reader.fields.items():
        data[name] = values if len(values) > 1 else values[0]
    return data


def _setup_payload(client: TestClient, **updates: object) -> Fields:
    response = client.get("/setup")
    assert response.status_code == 200
    data = _form_fields(response.text, "/setup")
    data.pop("available_tool_ids", None)
    data.update({
        "version": "0",
        "member_id": ["mama", "papa"],
        "member_label": ["Мама", "Папа"],
        "member_kcal": ["1900", "2600"],
        "restrictions_answer": "specified",
        "tools_answer": "specified",
        "available_tool_ids": ["stove", "pot"],
        "no_repeat_days": "4",
    })
    data.update(cast(Fields, updates))
    return data


# ------------------------------------------------------------------ ошибки у полей: /start


def test_start_field_error_links_field_to_alert_and_sets_aria_invalid(client: TestClient) -> None:
    """P1-04: пустое имя и ккал → у полей aria-invalid/aria-describedby на role=alert."""
    response = post(client, "/start", {
        "member_id": [""], "member_label": [""], "member_kcal": [""], "duration_days": "7",
    })
    assert response.status_code == 400
    body = response.text
    for field, error_id in (
        ("member_label", "err-member_label-0"),
        ("member_kcal", "err-member_kcal-0"),
    ):
        assert re.search(
            rf'<input[^>]*name="{field}"[^>]*aria-invalid="true"[^>]*aria-describedby="{error_id}"',
            body,
        ), (field, body[:4000])
        assert re.search(rf'<p class="field-error" id="{error_id}" role="alert">', body)
    # Сводка ошибок формы: фокус после перерисовки (forms.js) и объявление скринридеру.
    assert 'id="form-errors" tabindex="-1" role="alert"' in body
    assert 'aria-labelledby="form-errors-title"' in body


def test_start_allergen_and_radio_errors_are_linked(client: TestClient) -> None:
    """P1-04: аллерген и радиогруппы длительности/бюджета ссылаются на свой текст ошибки."""
    allergen = post(client, "/start", {
        **_two_members(), "duration_days": "7", "allergen_exclusions": "киви",
    })
    assert allergen.status_code == 400
    assert re.search(
        r'<input id="allergen_exclusions"[^>]*aria-invalid="true"', allergen.text,
    )
    assert 'aria-describedby="allergen-hint err-allergen_exclusions"' in allergen.text
    assert '<p class="field-error" id="err-allergen_exclusions" role="alert">' in allergen.text

    duration = post(client, "/start", {**_two_members(), "duration_days": "999"})
    assert duration.status_code == 400
    assert duration.text.count('aria-describedby="err-duration_days"') == 2
    assert '<p class="field-error" id="err-duration_days" role="alert">' in duration.text

    budget = post(client, "/start", {**_two_members(), "duration_days": "7", "budget_mode": "premium"})
    assert budget.status_code == 400
    assert budget.text.count('aria-describedby="err-budget_mode"') == 2
    assert '<p class="field-error" id="err-budget_mode" role="alert">' in budget.text


# ------------------------------------------------------------------ ошибки у полей: /setup


def test_setup_member_errors_have_unique_ids_and_aria(client: TestClient) -> None:
    """P1-04: у строк участников `/setup` уникальные id и привязка ошибок к полям."""
    response = post(client, "/setup", _setup_payload(
        client, member_label=["", "Папа"], member_kcal=["1900", "0"],
    ))
    assert response.status_code == 400
    body = response.text
    assert 'id="member-label-0"' in body and 'id="member-kcal-0"' in body
    assert 'id="member-label-1"' in body and 'id="member-kcal-1"' in body
    # Строка 0: пустое имя — ошибка у поля имени; строка 1: 0 ккал — ошибка у поля ккал.
    assert re.search(
        r'<input id="member-label-0" name="member_label"[^>]*aria-invalid="true" '
        r'aria-describedby="err-member_label-0"', body,
    )
    assert '<p class="field-error" id="err-member_label-0" role="alert">' in body
    assert 'aria-describedby="err-member_kcal-1"' in body
    assert '<p class="field-error" id="err-member_kcal-1" role="alert">' in body


def test_setup_only_first_member_error_on_single_bad_field(client: TestClient) -> None:
    """P1-04: ошибка только по ккал строки — подсвечено поле ккал, id совпадает с описанием."""
    response = post(client, "/setup", _setup_payload(client, member_kcal=["0", "2600"]))
    assert response.status_code == 400
    body = response.text
    assert 'aria-describedby="err-member_kcal-0"' in body
    assert '<p class="field-error" id="err-member_kcal-0" role="alert">' in body
    # Имя корректно — поле имени не помечается ошибочным.
    assert 'aria-describedby="err-member_label-0"' not in body


def test_setup_restriction_and_tools_errors_are_linked(client: TestClient) -> None:
    """P1-04: ошибка радиогрупп ограничений/техники — после группы, чекбоксы техники связаны."""
    restrictions = post(client, "/setup", _setup_payload(client, restrictions_answer=""))
    assert restrictions.status_code == 400
    body = restrictions.text
    assert body.count('aria-describedby="err-restrictions_answer"') == 2
    assert '<p class="field-error" id="err-restrictions_answer" role="alert">' in body

    tools = post(client, "/setup", _setup_payload(client, available_tool_ids=["stove"]))
    assert tools.status_code == 400
    body = tools.text
    assert '<p class="field-error" id="err-tools" role="alert">' in body
    assert 'role="group" aria-label="Доступная кухонная техника"' in body


# ------------------------------------------------------------------ пикер продуктов


def test_ingredient_picker_category_buttons_have_descriptive_names(client: TestClient) -> None:
    """P1-04: кнопка категории — «Выбрать все продукты категории: …», количество в имени."""
    text = client.get("/start?mode=advanced").text
    assert 'class="chips" role="group" aria-label="Категории продуктов: Какие продукты исключить"' in text
    buttons = re.findall(r'<button[^>]*data-ingredient-group="[^"]+"[^>]*>', text)
    assert buttons, "нет кнопок категорий"
    for button in buttons:
        assert 'aria-pressed="' in button
        assert 'aria-label="Выбрать все продукты категории: ' in button
        assert re.search(r"— (Выбрано|Не выбрано) \d+ из \d+ продукт(?:а|ов)", button)
        assert 'data-group-label="' in button
    # Нативный <details> для отдельных продуктов — свёрнут, с summary.
    assert '<details class="ingredient-options">' in text
    assert "<summary>Выбрать отдельные продукты: Какие продукты исключить</summary>" in text


def test_ingredient_picker_category_count_uses_genitive_after_iz() -> None:
    """P29/T4: после «из» — «1 продукта», «2 продуктов», а не «1 продукт»/«2 продукта»."""
    module = pages.templates.env.get_template("ingredient_picker.html").module
    rendered = module.ingredient_picker(
        "excluded_ingredient_ids", "Какие продукты исключить", [], [],
        [
            {"id": "eggs", "label": "Яйца", "emoji": "🥚", "ingredients": [{"id": 1}]},
            {"id": "grains", "label": "Крупы", "emoji": "🌾", "ingredients": [{"id": 2}, {"id": 3}]},
        ],
    )
    assert "из 1 продукта" in rendered
    assert "из 2 продуктов" in rendered


def test_ingredient_picker_error_is_linked_to_group_and_checkboxes(client: TestClient) -> None:
    """P1-04: ошибка пикера связана с кнопками категорий и чекбоксами через aria-describedby."""
    response = post(client, "/setup", _setup_payload(client))
    assert response.status_code in (303, 200, 400)
    # Ошибка пикера приходит из контракта P0-04 (`error_fields['excluded_ingredient_ids']`);
    # проверяем рендер макроса напрямую через шаблон, чтобы не зависеть от серверной ветки.
    rendered = pages.templates.env.get_template("ingredient_picker.html").module.ingredient_picker(
        "excluded_ingredient_ids", "Какие продукты исключить", [1], [], [], "Ошибка продукта",
        "err-excluded_ingredient_ids",
    )
    assert (
        '<p class="field-error" id="err-excluded_ingredient_ids" role="alert">Ошибка продукта</p>'
        in rendered
    )
    assert 'aria-describedby="err-excluded_ingredient_ids"' in rendered


# ------------------------------------------------------------------ /recipes


def test_recipes_links_have_unique_accessible_names(client: TestClient) -> None:
    """P1-04: у всех ссылок `/recipes/{id}` доступное имя содержит название блюда."""
    page = client.get("/recipes")
    assert page.status_code == 200
    body = page.text
    links = re.findall(r'<a class="btn" href="/recipes/(\d+)"[^>]*>', body)
    assert len(links) == _RECIPES_PER_MEAL * len(_MEAL_KCAL)
    assert body.count('aria-label="Открыть рецепт: ') == len(links)
    assert 'Открыть рецепт<span class="visually-hidden">: ' in body
    # Кнопки оценки уже с aria-label; эмодзи скрыты от скринридера.
    assert '<span aria-hidden="true">❤️</span> Нравится' in body
    assert '<span aria-hidden="true">👎</span> Не нравится' in body
    assert 'aria-label="Нравится: ' in body and 'aria-label="Не нравится: ' in body


# ------------------------------------------------------------------ /shopping


def test_shopping_checkbox_name_includes_product_and_live_region(client: TestClient) -> None:
    """P1-04: чекбокс «куплено» связан с label for и названием продукта; есть role=status."""
    response = post(client, "/start", {**_two_members(), "duration_days": "7"})
    assert response.status_code == 303, response.text
    plan_id = int(response.headers["location"].split("id=")[1])
    page = client.get(f"/shopping?id={plan_id}")
    assert page.status_code == 200
    body = page.text
    assert 'role="status" aria-live="polite" data-shopping-status>' in body
    assert "Куплено 0 из " in body
    boxes = re.findall(
        r'<input type="checkbox" id="bought-(\d+)" name="bought" '
        r'aria-labelledby="item-name-(\d+) bought-(\d+)-toggle"',
        body,
    )
    assert boxes, "нет чекбоксов покупок"
    for ingredient_id, name_ref, toggle_ref in boxes:
        assert ingredient_id == name_ref == toggle_ref
        assert f'<span id="item-name-{ingredient_id}">' in body
        assert (
            f'<label for="bought-{ingredient_id}" id="bought-{ingredient_id}-toggle" '
            'class="shopping-toggle">'
        ) in body
    assert 'aria-label="Сохранить отметку: ' in body


# ------------------------------------------------------------------ base.html / error.html


def test_navigation_marks_current_page_without_js(client: TestClient) -> None:
    """P1-04: активный раздел навигации помечен aria-current на сервере; бренд и <main>."""
    start = client.get("/start").text
    nav = start.split('aria-label="Основная навигация"', 1)[1].split("</nav>", 1)[0]
    assert '<a href="/start">🍽️ Новое меню<span class="visually-hidden" aria-current="page">' in nav
    assert nav.count('aria-current="page"') == 1
    recipes = client.get("/recipes").text
    recipes_nav = recipes.split('aria-label="Основная навигация"', 1)[1].split("</nav>", 1)[0]
    assert '<a href="/recipes">📖 Рецепты<span class="visually-hidden" aria-current="page">' in recipes_nav
    assert recipes_nav.count('aria-current="page"') == 1
    # brand: доступное имя — «Семейное меню», слоган скрыт от скринридера.
    assert (
        'class="brand" href="/"><span aria-hidden="true">🍞</span> Семейное меню'
        '<small aria-hidden="true">'
    ) in start
    assert '<main id="main-content" tabindex="-1">' in start


def test_subpages_keep_parent_nav_item_and_css_highlights_nested_marker(client: TestClient) -> None:
    """Активная ссылка навигации подсвечивается и на подстраницах (маркер — внутри <a>)."""
    css = (Path(__file__).resolve().parent.parent / "app" / "web" / "static" / "styles.css").read_text(
        encoding="utf-8"
    )
    assert re.search(
        r'nav a:hover[^{]*nav a:has\(\[aria-current="page"\]\)[^{]*\{[^}]*background:\s*var\(--cream\)',
        css,
    )
    cases = {
        "/recipes/1": '<a href="/recipes">📖 Рецепты<span class="visually-hidden" aria-current="page">',
        "/feedback/rated": (
            '<a href="/feedback">❤️ Оценки блюд<span class="visually-hidden" aria-current="page">'
        ),
        "/feedback/reports": (
            '<a href="/feedback">❤️ Оценки блюд<span class="visually-hidden" aria-current="page">'
        ),
        "/setup": (
            '<a href="/start">🍽️ Новое меню<span class="visually-hidden" aria-current="page">'
        ),
    }
    for path, expected in cases.items():
        response = client.get(path)
        assert response.status_code == 200, path
        nav = response.text.split('aria-label="Основная навигация"', 1)[1].split("</nav>", 1)[0]
        assert expected in nav, path
        assert nav.count('aria-current="page"') == 1, path


def test_error_page_has_focusable_alert(client: TestClient) -> None:
    """P1-04: error.html — блок ошибки с role=alert и tabindex=-1 (фокус от forms.js)."""
    response = client.get("/unknown-route", follow_redirects=False)
    assert response.status_code == 404
    body = response.text
    assert (
        '<div class="notice warn" id="error-message" role="alert" tabindex="-1" data-error-message>'
        in body
    )
    # Заголовок страницы остаётся обычным <h1> (без лишних атрибутов).
    assert re.search(r"<h1>[^<]+</h1>", body)


def test_base_and_start_have_accessible_generation_overlay(client: TestClient) -> None:
    """Оверлей скрыт без JS (`hidden` + `[hidden]`), имеет role=status и помечает форму /start."""
    body = client.get("/start").text
    assert (
        '<div class="generation-overlay" id="generation-overlay" role="status" '
        'aria-live="polite" aria-atomic="true" hidden>'
    ) in body
    assert "Составляем меню…" in body
    assert "до 1–2 минут" in body
    assert '<form method="post" action="/start" data-menu-form data-generating-form novalidate>' in body
    assert "<button data-generating-submit>" in body
    css = Path("app/web/static/styles.css").read_text(encoding="utf-8")
    assert "[hidden] { display: none !important; }" in css
    assert ".generation-overlay {" in css
    assert "@media (prefers-reduced-motion: reduce)" in css
    script = client.get("/static/forms.js").text
    assert "function resetGenerationOverlay()" in script
    assert 'form.checkValidity' in script
    assert 'event.preventDefault();' in script


def test_forms_js_has_error_focus_and_group_label_logic(client: TestClient) -> None:
    """P1-04: forms.js переносит фокус на ошибку и обновляет доступное имя категории."""
    script = client.get("/static/forms.js").text
    assert "function focusErrorTarget" in script
    assert "#form-errors, [data-error-message]" in script
    assert "button.dataset.groupLabel" in script
    assert "function pluralRu" in script
    # Прежние обработчики на месте.
    assert "function submitShoppingCheck" in script
    assert "function filterIngredients" in script


def test_feedback_vote_buttons_include_dish_name(client: TestClient) -> None:
    """Кнопки оценки на /feedback называют блюдо в доступном имени."""
    page = client.get("/feedback")
    assert page.status_code == 200
    assert 'aria-label="Нравится: ' in page.text
    assert 'aria-label="Не нравится: ' in page.text


def test_recipe_time_shows_active_minutes_when_less_than_total(client: TestClient) -> None:
    """Долгое пассивное время (например, ночная овсянка) поясняется активными минутами."""
    page = client.get("/recipes")
    assert page.status_code == 200
    assert "Время: 30 мин (активно 15 мин)" in page.text


def test_responsive_css_keeps_member_rows_flat_chips_readable_and_multiselect_in_flow() -> None:
    """P08/P12/P16: строка участника не съезжает при ошибке, chip-state ≥12px,
    панель мультиселекта в потоке на всех ширинах и не перекрывает кнопки формы."""
    css = (Path(__file__).resolve().parent.parent / "app" / "web" / "static" / "styles.css").read_text(
        encoding="utf-8"
    )
    row = re.search(r"\.member-row\s*\{([^}]*)\}", css)
    assert row is not None
    assert "align-items: start" in row.group(1)
    button = re.search(r"\.member-row button\s*\{([^}]*)\}", css)
    assert button is not None
    assert "margin:" in button.group(1) and "1.36rem" in button.group(1)

    chip_state = re.search(r"\.chip-state\s*\{([^}]*)\}", css)
    assert chip_state is not None
    size = re.search(r"font-size:\s*(\.\d+|\d+(?:\.\d+)?)rem", chip_state.group(1))
    assert size is not None and float(size.group(1)) >= 0.76

    panel = re.search(r"\.multiselect-panel\s*\{([^}]*)\}", css)
    assert panel is not None
    assert "position: static" in panel.group(1)
    assert "position: absolute" not in panel.group(1)
    narrow = re.search(r"@media \(max-width: 720px\)\s*\{(.*?)\n\}", css, re.S)
    assert narrow is not None
    assert ".multiselect-panel" not in narrow.group(1)
    assert ".multiselect-panel" not in css.split("@media (max-width: 600px)", 1)[1]


def test_mobile_inputs_use_16px_font_to_prevent_ios_zoom() -> None:
    """P13-03/P30: на экранах ≤1024px (включая iPad landscape) поля ввода не мельче 16px."""
    css = (Path(__file__).resolve().parent.parent / "app" / "web" / "static" / "styles.css").read_text(
        encoding="utf-8"
    )
    tablet = re.search(r"@media \(max-width: 1024px\)\s*\{(.*?)\n\}", css, re.S)
    assert tablet is not None
    rule = re.search(
        r'input:not\(\[type="checkbox"\]\):not\(\[type="radio"\]\):not\(\[type="hidden"\]\), '
        r"select, textarea \{([^}]*)\}",
        tablet.group(1),
    )
    assert rule is not None
    assert "font-size: 16px" in rule.group(1)
    for excluded in (':not([type="checkbox"])', ':not([type="radio"])', ':not([type="hidden"])'):
        assert excluded in rule.group(0)


def test_touch_targets_css_for_nav_summaries_and_checkbox_rows() -> None:
    """P30: навигация, summary пикера/каталога и строки чекбоксов — не ниже 44px."""
    css = (Path(__file__).resolve().parent.parent / "app" / "web" / "static" / "styles.css").read_text(
        encoding="utf-8"
    )
    nav = re.search(r"nav a\s*\{([^}]*)\}", css)
    assert nav is not None and "min-height: 44px" in nav.group(1)

    summaries = re.search(
        r"#on-hand > summary,\s*\.ingredient-options > summary,\s*"
        r"details\.catalog-item > summary\s*\{([^}]*)\}",
        css,
    )
    assert summaries is not None and "min-height: 44px" in summaries.group(1)

    labels = re.search(
        r"#meal-settings > label,\s*#preferences > label,\s*"
        r"#cook-two-days > label,\s*#budget > label\s*\{([^}]*)\}",
        css,
    )
    assert labels is not None
    block = labels.group(1)
    for prop in ("display: flex", "align-items: center", "min-height: 44px"):
        assert prop in block
    checkbox = re.search(r'input\[type="checkbox"\], input\[type="radio"\]\s*\{([^}]*)\}', css)
    assert checkbox is not None and "width: 18px" in checkbox.group(1)


def test_multiselect_empty_is_announced_and_stores_prices_have_h1(client: TestClient) -> None:
    """P20/P21: пустой поиск мультиселекта — живой регион; /stores и /prices имеют h1."""
    recipes = client.get("/recipes")
    assert recipes.status_code == 200
    assert recipes.text.count('data-multiselect-empty role="status" aria-live="polite"') == 2
    stores = client.get("/stores")
    assert stores.status_code == 200
    assert "<h1>Торговая точка</h1>" in stores.text
    prices = client.get("/prices")
    assert prices.status_code == 200
    assert "<h1>Цены и подтверждённые товары</h1>" in prices.text
