# Simple Menu Flow — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Дать пользователю один линейный путь «люди → запрещённые продукты → 7/31 день → меню + покупки + PDF», который реально генерирует план даже при 2600 ккал.

**Architecture:** Новый сервис `generate_quick_menu` поверх существующего `generate()`/`PlannerService` (техника = всё оборудование, порции до 3). Новый веб-роутер `/start` и `/menu`. Рецепты получают страницы и теги. Старые страницы остаются в админ-режиме.

**Tech Stack:** Python 3.12, FastAPI, Jinja2, SQLAlchemy 2.0, Pydantic v2, pytest, WeasyPrint.

**Spec:** `docs/superpowers/specs/2026-12-07-simple-menu-flow-design.md`

## Global Constraints

- Python `>=3.12,<3.13`; пакетный менеджер `uv`; `from __future__ import annotations` в каждом модуле.
- Модульные docstring и пользовательские строки — на русском; ссылка на спеку в docstring.
- Ruff: line-length 110, `E,F,W,I,UP,B,SIM,RUF`; mypy strict; форматтера нет.
- Деньги — целые копейки, количества — `Decimal`, float запрещён.
- `schema_version=3` для новых анкет/меню; старые снимки не переписывать.
- SQLite, loopback `127.0.0.1`, без новых зависимостей, без Docker/JS-фреймворков.
- Генерация: порция рецепта ≤ 3 (если собственный max рецепта выше — сохраняем его), шаг 0.25; `beam_width=8`, `max_candidates_per_meal=8`; 7 дней ≤ 10 с, 31 день ≤ 40 с на каталоге `data/e2e.db`.
- Все POST — с CSRF (`csrf_token`), редирект после POST — 303.

## Review Focus

- Исключённый пользователем продукт не попадает ни в одно блюдо (иначе аллергия/запрет).
- Цель 2600 ккал даёт меню с дневной суммой ±5%.
- Техника не блокирует генерацию: нет рецептов «из-за инструментов».
- Старые принятые меню открываются без изменений и без ошибок.
- Рецепт без фото/тегов отображается корректно, не падает.

---

### Task 1: Быстрый сервис генерации

**Files:**
- Create: `app/services/planner/quick.py`
- Test: `tests/test_quick_menu.py`

**Interfaces:**
- Consumes: `MenuRequest`, `Member`, `Recipe`, `Ingredient`, `Tool`, `PlanResult` (`app/services/contracts.py`); `generate(...)` (`app/services/planner/search.py`); `PlannerService` (`app/services/planner/service.py`); `CatalogService` (`app/services/recipes/service.py`); `tool_kind`/`EQUIPMENT` (`app/services/recipes/tool_kinds.py`).
- Produces:
  - `@dataclass(frozen=True) class QuickGeneration: result: PlanResult; plan_id: int | None`
  - `def generate_quick_menu(session: Session, *, members: list[Member], excluded_ingredient_ids: list[int], duration_days: Literal[7, 31], start_date: date | None = None) -> QuickGeneration`
  - `MAX_QUICK_SERVINGS: Decimal = Decimal("3")`
  - `QUICK_BEAM_WIDTH: int = 8`, `QUICK_CANDIDATES_PER_MEAL: int = 8`
  - `def quick_recipes(recipes: list[Recipe]) -> list[Recipe]` — копия с расширенными порциями.

- [ ] **Step 1: Write failing tests**

`tests/test_quick_menu.py`:
```python
def test_quick_menu_handles_2600_kcal(session):  # 60 рецептов из tests/factories
    result = generate_quick_menu(session, members=[Member(id="d", label="Даша", kcal_target=Decimal(2000)),
                                                  Member(id="s", label="Саша", kcal_target=Decimal(2600))],
                                 excluded_ingredient_ids=[], duration_days=7)
    assert result.result.status == "ready"
    assert result.plan_id is not None
    for day in range(7):
        kcal = {p.member_id: sum((q.nutrients.kcal for e in result.result.plan.entries
                                  if e.day == day for q in e.portions if q.member_id == p.member_id), Decimal(0))
                for p in result.result.plan.request_snapshot.members}
        assert abs(kcal["s"] - Decimal(2600)) <= Decimal(130)
```
```python
def test_quick_menu_uses_all_equipment_and_no_tool_block(session):
    # профиль без инструментов; результат не содержит tool_missing
    result = generate_quick_menu(session, members=[...], excluded_ingredient_ids=[], duration_days=7)
    assert result.result.status == "ready"
    assert result.result.plan.request_snapshot.available_tool_ids  # все инструменты-оборудование
```
```python
def test_quick_menu_excludes_chosen_ingredient(session):
    # исключить первый ингредиент; ни одно блюдо не содержит его
```
```python
def test_quick_recipes_raise_only_portions():
    from app.services.planner.quick import quick_recipes
    recipe = make_recipe(portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("1"), step=Decimal("0.25")))
    changed = quick_recipes([recipe])[0]
    assert changed.portion_rules.max == Decimal("3")
    assert recipe.portion_rules.max == Decimal("1")  # исходный не меняется
```

- [ ] **Step 2: Run tests, expect FAIL (module missing)**

`uv run pytest -q tests/test_quick_menu.py`

- [ ] **Step 3: Implement `app/services/planner/quick.py`**

- `quick_recipes`: `model_copy(update={"portion_rules": PortionRules(min=0.25, max=max(r.portion_rules.max if r.portion_rules else 0, 3), step=0.25), "scale_rules": ScaleRules(scalable=True, min=0.25, max=8)})`.
- `generate_quick_menu`: start_date = `start_date or datetime.now(ZoneInfo("Europe/Moscow")).date()`; `week_key = MenuPeriod(start_date=..., duration_days=...).key`.
- Сохранить `MenuRequest` через `ProfileService.save_week_request` (или `new_week_request` + update), затем `generate(...)` с расширенными рецептами, затем `PlannerService.save_plan` при ready (передав `expected_request_version`), иначе `save_draft`.
- Возвращать `QuickGeneration(result=result, plan_id=plan_id)`.

- [ ] **Step 4: Run tests, expect PASS**

- [ ] **Step 5: Commit** `feat(planner): быстрый сервис меню с расширенными порциями`

---

### Task 2: Страница `/start`

**Files:**
- Create: `app/web/routes/start.py`, `app/web/templates/start.html`
- Modify: `app/main.py` (include router), `app/web/routes/pages.py` (index → redirect `/start`)
- Test: `tests/test_web_start.py`

**Interfaces:**
- Consumes: `generate_quick_menu` (Task 1), `ingredient_groups` (`app/web/preferences.py`), `templates` (`pages.py`), `posted_form` (`app/web/security.py`).
- Produces: `router = APIRouter()`; маршруты `GET /start`, `POST /start`, `GET /menu`.

- [ ] **Step 1: Failing tests** `tests/test_web_start.py`
  - `test_start_page_shows_members_exclusions_and_durations`: GET `/start` → 200, есть `name="member_label"`, формулировки «7 дней» и «31 день».
  - `test_start_generates_two_eight_hour_and_2600_and_redirects_to_menu`: POST двумя людьми 2000/2600, 7 дней → 303 на `/menu?id=…`; затем GET меню → 200 и оба имени.
  - `test_start_exclusion_is_respected`: исключить ингредиент через checkbox → ID нет в ингредиентах меню.

- [ ] **Step 2: Run, FAIL**
- [ ] **Step 3: Implement**
  - `start.html`: секции «Кто ест», «Что нельзя», «На сколько дней»; JS-кнопки добавления/удаления человека по образцу `profile_fields.html`.
  - `POST /start` парсит `member_label`/`member_kcal`, `excluded_ingredient_ids` (getlist), `duration_days` ∈ {7,31}; ошибки — `BadInputError` по-русски; при successful — 303 `/menu?id=N` или страница причин.
  - `GET /menu?id=`: `_plan_context(session, None, id)` из pages; шаблон `menu.html` (сетка дней/приёмов, ккал, ссылки PDF/покупки).
  - В `pages.index` — `RedirectResponse("/start", 303)`.
- [ ] **Step 4: PASS**
- [ ] **Step 5: Commit** `feat(web): простой старт меню`

---

### Task 3: Рецепты: страницы, фото, теги

**Files:**
- Create: `app/services/recipes/tags.py`, `app/web/templates/recipes.html`, `app/web/templates/recipe_page.html`
- Modify: `app/services/recipes/service.py` (update tags/images при сохранении), `app/web/forms.py::recipe_from_form`, `app/web/routes/pages.py` (маршруты `/recipes`, `/recipes/{id}`, фото), `app/web/templates/recipe_form.html`
- Test: `tests/test_recipe_tags.py`

**Interfaces:**
- Produces:
  - `KNOWN_TAGS: tuple[str, ...]` («жарка», «тушёные», «запечённые», «варка», «на пару», «салат», «суп», «выпечка», «быстрое»)
  - `def normalize_tag(value: str) -> str`; `def tag_label(tag: str) -> str`
  - `def recipe_from_form(...)` дополняется `image_url`, `tags`.
  - `GET /recipes`, `GET /recipes/{recipe_id}`, `GET /recipe-photo/{recipe_id}` (для ссылок http/https — редирект только если URL начинается с http/https, иначе 404).

- [ ] **Step 1: Failing tests**
  - `test_tag_normalization`: «Жарка», « жарка », «жарить» → `жарка`.
  - `test_recipe_form_saves_image_and_tags`: POST `/catalog/recipe` с `image_url` и `tags=завтрак,варка` → в рецепте `image.source_url` и `metadata.tags == ["завтрак","варка"]`.
  - `test_recipes_page_lists_approved_with_tags`: GET `/recipes` → 200, название рецепта и тег.
  - `test_recipe_page_renders_steps_and_ingredients`.
- [ ] **Step 2: Run, FAIL**
- [ ] **Step 3: Implement** (tags.py, форма, view, шаблоны; тема карточек с фото `<img>`).
- [ ] **Step 4: PASS**
- [ ] **Step 5: Commit** `feat(recipes): страницы рецептов, фото и теги`

---

### Task 4: Навигация и связка «Меню → Покупки/PDF»

**Files:**
- Modify: `app/web/templates/base.html`, `app/web/templates/menu.html`, `app/web/routes/start.py`, `app/web/routes/pages.py` (`/shopping` и `/pdf` работают по `id`)
- Test: `tests/test_web_start.py` (дополнение)

**Interfaces:**
- Consumes: `/menu`, `/shopping?id=`, `/pdf?id=`, `/shopping/pdf?id=`.

- [ ] **Step 1: Failing tests**
  - `test_menu_page_links_to_shopping_and_pdf`: в HTML есть `/shopping?id=N`, `/pdf?id=N`.
  - `test_shopping_page_by_id_shows_totals`: после генерации 7 дней список содержит агрегированное количество (например, «г» и продукт).
  - `test_shopping_pdf_by_id_returns_pdf`: 200, `%PDF`.
- [ ] **Step 2: FAIL → 3 implement → 4 PASS → 5 commit** `feat(web): навигация меню, покупки и PDF`

---

### Task 5: Регрессия и проверки

**Files:**
- Modify: только падающие устаревшие assertions, если новый поток их затрагивает.

- [ ] **Step 1:** `uv run pytest -q` — зелёный.
- [ ] **Step 2:** `uv run ruff check app scripts tests` — чисто.
- [ ] **Step 3:** `uv run mypy app` — чисто.
- [ ] **Step 4:** Commit при правках `chore: регрессия простого потока`.

---

### Task 6: Приёмка через DOM/HTML (оркестратор лично)

- Временная БД из `data/e2e.db` (копия), `MP_CONFIG` на временный TOML.
- Сценарии: 1 человек 1800; 2 человека 2000/2600; 4 человека 1600–2400; исключение «рыба»; 7 и 31 день; PDF меню и покупок; сохранение рецепта с фото/тегами.
- Приёмка через DOM/HTML (Playwright, анализ `page.content()`/селекторов/кодов ответов), БЕЗ скриншотов.
- Проверить отсутствие JS-ошибок и 500 в консоли/сети.
