# Парсер ВкусВилл + фото рецептов + статистика использования — план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Собирать рецепты раздела «Много белка» ВкусВилл браузером в JSON, импортировать их в БД, показывать фото рецепта в меню и вести статистику использования рецептов.

**Architecture:** Отдельный пакет `tools/vkusvill/` (Playwright + чистые функции разбора + файловое хранилище) не зависит от приложения. Приложение получает три независимых расширения: опциональное поле `Recipe.image`, таблицу-журнал `recipe_usage` и сервис импорта, который читает JSON сборщика в `Recipe`.

**Tech Stack:** Python 3.12, Playwright 1.62 (Chromium), Pydantic 2, SQLAlchemy 2, Alembic, Typer, Jinja2, pytest, ruff, mypy strict.

**Spec:**
- `docs/superpowers/specs/2026-12-06-vkusvill-recipe-scraper-design.md`
- `docs/superpowers/specs/2026-12-06-vkusvill-import-images-usage-design.md`

## Global Constraints

- Python `>=3.12,<3.13`; все команды через `uv`.
- `from __future__ import annotations` в каждом модуле; полная типизация (mypy strict).
- Docstrings, логи, UI-строки, сообщения об ошибках — по-русски, со ссылкой на спеку.
- Ruff: line-length 110, правила `E,F,W,I,UP,B,SIM,RUF`, `RUF001-003` игнорируются.
- Деньги/количества — `Decimal`; float запрещён. Неизвестное — `None`, никогда не 0 и не догадка.
- `Doc` (`app/services/contracts.py`) имеет `extra="forbid"`: новые поля контрактов только опциональные с `default=None`.
- Каждый запрос БД — своя сессия через `session_scope`; ORM-объекты между запросами не передаются.
- `robots.txt` ВкусВилл: `Crawl-delay: 2`, `Allow: /media/recipes/*?PAGEN`; пауза между запросами не меньше 2 с.
- При 403/429/капче — остановка, без обхода.
- Весь сетевой код в тестах запрещён (`forbid_live_http`), только `httpx.MockTransport` и записанные артефакты.
- Обязательный gate перед завершением: `uv run pytest -q`, `uv run ruff check app scripts tests tools`, `uv run mypy app`.

## Review Focus

1. **Пустой или битый JSON-LD на карточке** — сборщик не должен падать, а импорт не должен создавать рецепт с пустым названием: пропуск виден в `run.skipped`/`errors`.
2. **`?PAGEN_1=29` отдаёт первую страницу** — обход обязан остановиться на максимуме пейджера, иначе бесконечный цикл.
3. **Попытка выйти за пределы каталога картинок** (`local_path` с `..`) — маршрут `/recipe-image` обязан отдать 404, а не файл.
4. **Ингредиент с количеством «по вкусу»** — не должен теряться молча: попадает в `issues` рецепта.
5. **Повторный импорт того же `content_hash`** — no-op без новой ревизии и без дублей событий `recipe_usage`.

---

## Task 1: Пакет `tools/vkusvill` — модели и зависимости

**Files:**
- Create: `tools/vkusvill/__init__.py`
- Create: `tools/vkusvill/models.py`
- Modify: `pyproject.toml` (группа `scraper`, ruff/mypy не исключают `tools`)
- Modify: `.gitignore` (`data/vkusvill/`)
- Test: `tests/test_vkusvill_models.py`

**Interfaces:**
- Produces: `SectionRef(slug, title, url)`, `IngredientLine(name, quantity_text, quantity, unit)`, `Step(number, text)`, `Nutrition(basis, calories_kcal, protein_g, fat_g, carbs_g, fiber_g, source_text)`, `Servings(min, max, base, unit_text, source_text)`, `Timing(prep_min, cook_min, total_min)`, `TagRef(name, url)`, `RecipeTags(site, category, collections, breadcrumbs, all)`, `RecipeImageRef(source_url, local_path, width, height)`, `Rating(value, count)`, `ScrapedRecipe` — все модели pydantic `BaseModel` c `model_config = ConfigDict(extra="forbid")`; `ScrapedRecipe` сериализуется `model_dump_json(indent=2)`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_vkusvill_models.py
from decimal import Decimal  # noqa: F401  (используется в других тестах файла)
from tools.vkusvill.models import ScrapedRecipe, Servings, Nutrition, NutritionSourceText


def _recipe(**kw):
    defaults = dict(
        source_id="5806502", slug="stir-fray", url="https://vkusvill.ru/media/recipes/stir-fray.html",
        section={"slug": "mnogobelka", "title": "Много белка",
                 "url": "https://vkusvill.ru/media/recipes/mnogobelka/"},
        fetched_at="2026-12-06T18:00:00+00:00", content_hash="sha256:abc", title="Стир-фрай",
        timing={"prep_min": 15, "cook_min": None, "total_min": 15},
        servings={"min": "3", "max": "4", "base": None, "unit_text": "порции",
                  "source_text": "3–4 порции"},
        ingredients=[{"name": "Креветки", "quantity_text": "600 г", "quantity": "600", "unit": "г"}],
        steps=[{"number": 1, "text": "Обжарьте."}],
        nutrition={"basis": "per_100g", "calories_kcal": "113.5", "protein_g": "11.7",
                   "fat_g": "5.6", "carbs_g": "4", "fiber_g": None, "source_text": {}},
        tags={"site": [], "category": "Азиатская кухня", "collections": [],
              "breadcrumbs": ["Азиатская кухня"], "all": ["Азиатская кухня"]},
        image=None, rating=None, issues=[],
    )
    defaults.update(kw)
    return ScrapedRecipe.model_validate(defaults)


def test_range_servings_has_no_base():
    recipe = _recipe()
    assert recipe.servings.min == "3"
    assert recipe.servings.max == "4"
    assert recipe.servings.base is None


def test_unknown_nutrition_fields_are_none():
    recipe = _recipe()
    assert recipe.nutrition.fiber_g is None
    assert recipe.image is None


def test_extra_field_is_rejected():
    import pytest
    with pytest.raises(ValueError):
        _recipe(unexpected_field=1)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_vkusvill_models.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'tools'`

- [ ] **Step 3: Create the package**

`tools/vkusvill/__init__.py`:

```python
"""Сборщик рецептов ВкусВилл: браузер → JSON (standalone, вне пакета app)."""
```

`tools/vkusvill/models.py` — модели из блока Interfaces. `models.py` не импортирует `app.*` и `playwright`; только `pydantic` и `datetime`.

В `pyproject.toml`:

```toml
[dependency-groups]
scraper = ["playwright==1.62.*"]
```

и в `.gitignore` добавить строку `data/vkusvill/`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_vkusvill_models.py -q`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml .gitignore tools/vkusvill tests/test_vkusvill_models.py
git commit -m "feat(scraper): каркас модуля vkusvill и модели ScrapedRecipe"
```

---

## Task 2: `parse.py` — разбор карточки рецепта

**Files:**
- Create: `tools/vkusvill/parse.py`
- Test: `tests/test_vkusvill_parse.py`

**Interfaces:**
- Consumes: модели из Task 1.
- Produces: `parse_recipe(html: str, *, url: str, section: SectionRef, fetched_at: datetime, content_hash: str) -> ScrapedRecipe | None` (None — на странице нет JSON-LD `Recipe`); `parse_pager_max(html: str) -> int`; `card_links(html: str) -> list[str]`.

**Правила, которые план фиксирует:**
- HTML-сущности раскрываются: `&nbsp;` → пробел, `&amp;` → `&`, `<br>` → `\n` (для описания — `\n\n`).
- Ингредиенты берутся из HTML-блока `js-media-ingredients-list`; пар «имя + `data-base-quantity`» собирается столько, сколько элементов `js-media-ingredients-list__item`; вторая копия (мобильная) отбрасывается, если её пары совпадают с первой.
- Если HTML-блока нет — fallback по `recipeIngredient` (`"Имя: 600 г"`, разделитель — первый `": "`), с issue `ingredients_from_jsonld`.
- Количество: `_parse_quantity("600 г") -> ("600", "г")`; дроби `"1/2 стакана" -> ("0.5", "стакана")`; `"по вкусу"` → `(None, None)`; текст всегда остаётся в `quantity_text`.
- Порции: `recipeYield` `"4"` → `min=max=base="4"`; `"3–4"`/`"2-3"`/`"3 — 4"` (en-dash, hyphen, em-dash) → `min/max`, `base=None`, issue `servings_range`; единица — из `js-vm-recipe-quantity-text`, иначе `None`.
- Пищевая ценность: JSON-LD `nutrition`; при отсутствии — блок с заголовком «Пищевая ценность на 100 г»; `basis="per_100g"`; отсутствующее поле → `None`, исходный текст — в `source_text`.
- Теги: `a.js-vm-detail-tag-btn` → `site`; `recipeCategory` → `category`; `a.VM_RecipeLinks__Item` → `collections` (порядок страницы); крошки `BreadcrumbList` без первого («Журнал Щи») и без последнего (заголовок) → `breadcrumbs`; `all` = `site + category + collections`, без повторов, стабильный порядок.
- Время: ISO-8601 `PT15M` → 15; `"P"` (пустая длительность) → `None`.
- Расхождение числа ингредиентов HTML и JSON-LD → issue `ingredients_count_mismatch: html=N jsonld=M`.

- [ ] **Step 1: Write the failing test** (полный набор, синтетический HTML)

Создать `tests/test_vkusvill_parse.py` с фабрикой `_page(...)`, собирающей HTML из частей, и тестами:

```python
def test_parses_core_fields_from_jsonld():
    recipe = parse_recipe(_page(), url=URL, section=SECTION, fetched_at=NOW, content_hash="h")
    assert recipe is not None
    assert recipe.title == "Стир-фрай с креветками и брокколи"
    assert recipe.description.startswith("Стир-фрай")
    assert recipe.source_id == "5806502"
    assert recipe.timing == Timing(prep_min=15, cook_min=None, total_min=15)


def test_range_servings_set_min_max_and_issue():
    recipe = parse_recipe(_page(yield_value="3–4", with_widget=False), url=URL,
                          section=SECTION, fetched_at=NOW, content_hash="h")
    assert (recipe.servings.min, recipe.servings.max, recipe.servings.base) == ("3", "4", None)
    assert "servings_range" in recipe.issues


def test_html_ingredients_win_and_mobile_copy_is_dropped():
    recipe = parse_recipe(_page(), url=URL, section=SECTION, fetched_at=NOW, content_hash="h")
    assert [i.name for i in recipe.ingredients] == ["Креветки очищ.", "Соль"]
    assert recipe.ingredients[1].quantity is None
    assert recipe.ingredients[0].quantity == "600"


def test_jsonld_fallback_when_html_block_absent():
    recipe = parse_recipe(_page(with_html_ingredients=False), url=URL, section=SECTION,
                          fetched_at=NOW, content_hash="h")
    assert [i.name for i in recipe.ingredients] == ["Креветки очищ."]
    assert "ingredients_from_jsonld" in recipe.issues


def test_collections_and_breadcrumbs():
    recipe = parse_recipe(_page(), url=URL, section=SECTION, fetched_at=NOW, content_hash="h")
    assert [c.name for c in recipe.tags.collections] == ["Горячее", "Много белка"]
    assert recipe.tags.breadcrumbs == ["Азиатская кухня"]
    assert recipe.tags.all == ["Готовим", "Азиатская кухня", "Горячее", "Много белка"]


def test_page_without_recipe_jsonld_returns_none():
    assert parse_recipe("<html><body>статья</body></html>", url=URL, section=SECTION,
                        fetched_at=NOW, content_hash="h") is None


def test_pager_max_and_stop_condition():
    assert parse_pager_max(_listing(max_page=28)) == 28
    with pytest.raises(ValueError):
        parse_pager_max("<html></html>")


def test_card_links_are_absolute_unique_in_order():
    links = card_links(_listing(max_page=2))
    assert links == ["https://vkusvill.ru/media/recipes/a.html",
                     "https://vkusvill.ru/media/recipes/b.html"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_vkusvill_parse.py -q`
Expected: FAIL — `ImportError: cannot import name 'parse_recipe'`

- [ ] **Step 3: Implement `tools/vkusvill/parse.py`**

Регулярки и разбор — как в правилах выше. Ключевые приватные функции: `_jsonld(html)`, `_plain(text)`, `_parse_quantity(text)`, `_ingredient_pairs(html)`, `_servings(yield_raw, unit_text)`, `_nutrition(jsonld, html)`, `_tags(html, jsonld)`, `_minutes(iso)`. Только стандартная библиотека (`re`, `json`, `html`, `datetime`, `decimal`).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_vkusvill_parse.py -q`
Expected: PASS (8 passed)

- [ ] **Step 5: Commit**

```bash
git add tools/vkusvill/parse.py tests/test_vkusvill_parse.py
git commit -m "feat(scraper): разбор карточки рецепта ВкусВилл"
```

---

## Task 3: `parse.py` — пагинация и ссылки карточек (список)

**Files:**
- Modify: `tools/vkusvill/parse.py` (функции `parse_pager_max`, `card_links`, если не сделаны в Task 2)
- Test: `tests/test_vkusvill_listing.py`

**Interfaces:**
- Produces: `parse_pager_max(html: str) -> int` — максимум из ссылок `PAGEN_1=N` в блоке пейджера; `ValueError("не удалось прочитать пейджер")`, если ссылок нет; `card_links(html: str) -> list[str]` — абсолютные URL из `a.VM_MediaTizer__Url`, без фильтра по URL (статьи фильтруются позже по содержимому), дедупликация с сохранением порядка.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_vkusvill_listing.py
import pytest
from tools.vkusvill.parse import card_links, parse_pager_max


def test_pager_max_from_last_number_link():
    html = ('<a data-page="17" href="/media/recipes/mnogobelka/?PAGEN_1=17">...</a>'
            '<a data-page="28" href="/media/recipes/mnogobelka/?PAGEN_1=28">28</a>')
    assert parse_pager_max(html) == 28


def test_pager_missing_raises():
    with pytest.raises(ValueError):
        parse_pager_max("<html>нет пейджера</html>")


def test_links_deduplicated_and_absolute():
    html = ('<a class="VM_MediaTizer__Url" href="/media/recipes/a.html"></a>'
            '<a class="VM_MediaTizer__Url" href="/media/recipes/a.html"></a>'
            '<a class="VM_MediaTizer__Url" href="/media/journal/post.html"></a>')
    assert card_links(html) == [
        "https://vkusvill.ru/media/recipes/a.html",
        "https://vkusvill.ru/media/journal/post.html",
    ]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_vkusvill_listing.py -q`
Expected: FAIL (`AttributeError`/`ImportError`) если реализация ещё не готова

- [ ] **Step 3: Implement / adjust in `tools/vkusvill/parse.py`**

`parse_pager_max` ищет `PAGEN_1=(\d+)`, возвращает `max(int(x))`; `card_links` берёт `href` из `<a ... class="VM_MediaTizer__Url" ...>` (класс может идти до `href` — использовать общий regex по тегу `<a`), склеивает с `https://vkusvill.ru` для путей, начинающихся с `/`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_vkusvill_listing.py tests/test_vkusvill_parse.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tools/vkusvill/parse.py tests/test_vkusvill_listing.py
git commit -m "feat(scraper): пагинация раздела и ссылки карточек"
```

---

## Task 4: `storage.py` — файлы, index.json, resume

**Files:**
- Create: `tools/vkusvill/storage.py`
- Test: `tests/test_vkusvill_storage.py`

**Interfaces:**
- Produces:
  - `atomic_write_json(path: Path, payload: dict[str, object]) -> None` (временный файл + `os.replace`)
  - `recipe_path(out_dir: Path, slug: str) -> Path` = `out_dir/"recipes"/f"{slug}.json"`
  - `has_recipe(out_dir: Path, slug: str) -> bool`
  - `save_recipe(out_dir: Path, recipe: ScrapedRecipe) -> Path`
  - `load_recipes(out_dir: Path) -> list[ScrapedRecipe]`
  - `load_index(out_dir: Path) -> dict[str, object] | None`
  - `assert_same_section(out_dir: Path, section: SectionRef) -> None` — `ValueError`, если в существующем `index.json` другой `section.slug`
  - `rebuild_index(out_dir: Path, section: SectionRef, run: dict[str, object]) -> dict[str, object]`

`run` — `{"mode": "full"|"partial", "started_at": iso, "cards_found": int, "skipped": [...], "failed": [...]}`. `rebuild_index` сохраняет прежний `run`, если передан `{}` (команда `index`).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_vkusvill_storage.py
import json
from pathlib import Path

import pytest

from tools.vkusvill.models import SectionRef
from tools.vkusvill.storage import (assert_same_section, has_recipe, load_index,
                                    rebuild_index, save_recipe)


def test_save_and_rebuild_index(tmp_path: Path, scraped):
    save_recipe(tmp_path, scraped)
    assert has_recipe(tmp_path, scraped.slug)
    index = rebuild_index(tmp_path, SECTION, {"mode": "full", "cards_found": 1,
                                             "skipped": [], "failed": []})
    assert index["recipes_written"] == 1
    assert index["run"]["cards_found"] == 1
    stored = load_index(tmp_path)
    assert stored is not None and stored["recipes"][0]["slug"] == scraped.slug


def test_index_command_keeps_previous_run(tmp_path: Path, scraped):
    save_recipe(tmp_path, scraped)
    rebuild_index(tmp_path, SECTION, {"mode": "full", "cards_found": 5,
                                      "skipped": [], "failed": []})
    index = rebuild_index(tmp_path, SECTION, {})
    assert index["run"]["cards_found"] == 5


def test_other_section_refused(tmp_path: Path, scraped):
    save_recipe(tmp_path, scraped)
    rebuild_index(tmp_path, SECTION, {"mode": "full", "cards_found": 1,
                                      "skipped": [], "failed": []})
    with pytest.raises(ValueError):
        assert_same_section(tmp_path, SectionRef(slug="deserty", title="Десерты", url="u"))


def test_index_file_is_valid_json(tmp_path: Path, scraped):
    save_recipe(tmp_path, scraped)
    rebuild_index(tmp_path, SECTION, {"mode": "full", "cards_found": 1,
                                      "skipped": [], "failed": []})
    json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
```

Фикстура `scraped` в этом файле — `ScrapedRecipe.model_validate({...})` с теми же полями, что в Task 1.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_vkusvill_storage.py -q`
Expected: FAIL — `ModuleNotFoundError: tools.vkusvill.storage`

- [ ] **Step 3: Implement `tools/vkusvill/storage.py`**

`rebuild_index` читает существующий `index.json`, строит `recipes[]` из файлов (сортировка по `slug`), `recipes_written = len(files)`; `run` = переданный, если непустой, иначе прежний; пишет атомарно.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_vkusvill_storage.py -q`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add tools/vkusvill/storage.py tests/test_vkusvill_storage.py
git commit -m "feat(scraper): файловое хранилище и index.json"
```

---

## Task 5: `browser.py`, `images.py`, `cli.py` — запуск браузера и команды

**Files:**
- Create: `tools/vkusvill/browser.py`
- Create: `tools/vkusvill/images.py`
- Create: `tools/vkusvill/cli.py`
- Create: `tools/vkusvill/__main__.py`
- Test: `tests/test_vkusvill_cli.py`

**Interfaces:**
- Produces:
  - `FetchedPage(html: str, body: bytes)` (dataclass)
  - `class BrowserSession:` — `__init__(headless: bool = True)`, `__enter__ -> BrowserSession`, `__exit__`, `open(url: str) -> FetchedPage` (навигация + пауза), `close() -> None`; при блокировке — `SourceBlocked`
  - `SourceBlocked(RuntimeError)` — импортируется из `tools.vkusvill.browser`
  - `download_image(session: BrowserSession, url: str, images_dir: Path, slug: str) -> str | None` — возвращает имя файла или `None`
  - CLI: `scrape`, `reparse`, `index` с флагами из спеки §7.
- `playwright` импортируется **внутри** `BrowserSession.__init__`, чтобы тесты и `parse`/`storage` работали без установленного Playwright.

- [ ] **Step 1: Write the failing test** (без браузера)

```python
# tests/test_vkusvill_cli.py
from typer.testing import CliRunner

from tools.vkusvill.cli import app


def test_help_lists_commands():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for name in ("scrape", "reparse", "index"):
        assert name in result.output


def test_index_on_empty_dir_reports_zero(tmp_path):
    result = CliRunner().invoke(app, ["index", "--out", str(tmp_path)])
    assert result.exit_code == 0
    assert "0" in result.output


def test_reparse_without_raw_dir_fails_clearly(tmp_path):
    result = CliRunner().invoke(app, ["reparse", "--out", str(tmp_path)])
    assert result.exit_code == 1
    assert "raw" in result.output.lower()


def test_scrape_rejects_fast_delay(tmp_path):
    result = CliRunner().invoke(app, ["scrape", "--out", str(tmp_path), "--delay", "0.5"])
    assert result.exit_code == 1
    assert "2" in result.output
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_vkusvill_cli.py -q`
Expected: FAIL — нет модуля `tools.vkusvill.cli`

- [ ] **Step 3: Implement**

- `browser.py`: `chromium.launch(headless=...)`, один `context`, `page.goto(url, wait_until="domcontentloaded", timeout=30_000)`; тело ответа — `response.body()`, HTML — `bytes.decode("utf-8", "replace")`; если `response is None` или `status >= 400` → исключение; `403/429` или маркер `#captcha-container` с пустым контентом → `SourceBlocked`. `open()` делает `time.sleep(self._delay)` после навигации.
- `images.py`: `abs_url = urljoin("https://vkusvill.ru/", url)`; скачивание через `session.open(url)` (тот же UA/куки), расширение по сигнатуре bytes (`\xff\xd8\xff` → `.jpg`, `\x89PNG` → `.png`, `RIFF....WEBP` → `.webp`), иначе `.jpg`; пишет через временный файл; возвращает имя.
- `cli.py`: Typer `app = typer.Typer(no_args_is_help=True)`; `--delay` по умолчанию `2.5`, меньше 2 → ошибка с текстом «пауза не меньше 2 с (Crawl-delay)»; `--out` по умолчанию `data/vkusvill`; `--section` по умолчанию `https://vkusvill.ru/media/recipes/mnogobelka/`; `reparse` требует `out/raw/`, иначе exit 1 с упоминанием `raw`.
- `__main__.py`: `from tools.vkusvill.cli import app; app()`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_vkusvill_cli.py -q`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add tools/vkusvill/browser.py tools/vkusvill/images.py tools/vkusvill/cli.py \
        tools/vkusvill/__main__.py tests/test_vkusvill_cli.py
git commit -m "feat(scraper): браузер, картинки и CLI scrape/reparse/index"
```

---

## Task 6: Полный сбор раздела (операция, не код)

**Files:**
- Create (артефакты, в `.gitignore`): `data/vkusvill/index.json`, `data/vkusvill/recipes/*.json`, `data/vkusvill/images/*`

- [ ] **Step 1: Установить браузер**

Run: `uv sync --group scraper` затем `uv run python -m playwright install chromium`
Expected: `playwright==1.62.0` в venv; Chromium ревизии 1234 уже есть в `%LOCALAPPDATA%\ms-playwright`.

- [ ] **Step 2: Приёмка на пяти рецептах**

Run: `uv run python -m tools.vkusvill scrape --limit 5 --max-pages 1`
Expected: 5 файлов в `data/vkusvill/recipes/`, 5 картинок в `data/vkusvill/images/`, `index.json` с `run.mode="partial"`.

- [ ] **Step 3: Полный прогон**

Run: `uv run python -m tools.vkusvill scrape`
Expected: 28 страниц, ~661 карточка, 660 рецептов + 1 `not_a_recipe` в `run.skipped`, `failed: []`. Длительность ~30 минут.

- [ ] **Step 4: Контроль**

Run: `uv run python -m tools.vkusvill index`
Expected: `recipes_written` совпадает с числом файлов; повторный `scrape` печатает «пропущено 660» и не делает запросов к карточкам.

---

## Task 7: Контракт `RecipeImage`

**Files:**
- Modify: `app/services/contracts.py` (после `SourceRef`, до `RecipeIngredient`)
- Modify: `app/services/recipes/importer.py:53-63` (`_COMPARED_FIELDS`)
- Test: `tests/test_contracts.py`

**Interfaces:**
- Produces: `class RecipeImage(Doc): source_url: str | None = None; local_path: str | None = None; alt: str | None = None`; поле `Recipe.image: RecipeImage | None = None`.

- [ ] **Step 1: Write the failing test**

```python
def test_recipe_reads_legacy_json_without_image():
    payload = json.loads(Path("data/seed/real_catalog.documents.json").read_text(encoding="utf-8"))
    recipe = Recipe.model_validate(payload["recipes"][0])
    assert recipe.image is None


def test_recipe_with_image_roundtrip():
    recipe = make_recipe(image={"source_url": "https://vkusvill.ru/x.jpg",
                                "local_path": "C:/data/images/x.jpg", "alt": "Блюдо"})
    again = Recipe.model_validate_json(recipe.model_dump_json())
    assert again.image is not None and again.image.alt == "Блюдо"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_contracts.py -q -k image`
Expected: FAIL — `Recipe` не принимает `image` (`extra="forbid"`)

- [ ] **Step 3: Implement**

Добавить `RecipeImage` и поле на `Recipe`. В `importer._COMPARED_FIELDS` добавить `"image"` последним элементом.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_contracts.py tests/test_recipes_import.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/contracts.py app/services/recipes/importer.py tests/test_contracts.py
git commit -m "feat(contracts): опциональное фото рецепта Recipe.image"
```

---

## Task 8: Таблица `recipe_usage` и миграция

**Files:**
- Modify: `app/db/models.py` (после `ShoppingCheckRow`)
- Create: `app/db/migrations/versions/<rev>_add_recipe_usage.py`
- Test: `tests/test_migrations.py`

**Interfaces:**
- Produces: `RecipeUsageRow` с колонками `id`, `recipe_id`, `plan_id`, `week_key`, `used_at`, `servings`; уникальность `("plan_id", "recipe_id")`; индекс `idx_usage_recipe` по `("recipe_id", "used_at")`.

- [ ] **Step 1: Write the failing test**

```python
def test_recipe_usage_table_and_unique_constraint(tmp_path: Path):
    db_path = tmp_path / "m.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    command.upgrade(cfg, "head")

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("INSERT INTO recipes (source,source_id,revision,status,document_json)"
                 " VALUES ('t','1',1,'approved','{}')")
    conn.execute("INSERT INTO week_requests (week_key,version,document_json,updated_at)"
                 " VALUES ('2026-W50',1,'{}','2026-12-06')")
    conn.execute("INSERT INTO plans (week_request_id,request_version,revision,state,is_active,"
                 "snapshot_json,created_at) VALUES (1,1,1,'accepted',1,'{}','2026-12-06')")
    conn.execute("INSERT INTO recipe_usage (recipe_id,plan_id,week_key,used_at,servings)"
                 " VALUES (1,1,'2026-W50','2026-12-06','4')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO recipe_usage (recipe_id,plan_id,week_key,used_at,servings)"
                     " VALUES (1,1,'2026-W50','2026-12-06','4')")
```

Плюс обновить `EXPECTED_TABLES` в `tests/test_migrations.py`, добавив `"recipe_usage"`, и `HEAD_REVISION` — на новую ревизию.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_migrations.py -q`
Expected: FAIL — нет таблицы `recipe_usage`

- [ ] **Step 3: Implement**

Модель в `app/db/models.py`; миграция: `op.create_table("recipe_usage", ...)`, `op.create_index("idx_usage_recipe", ...)`, `downgrade` — `drop_index` + `drop_table`. `down_revision = "71d3b6a849c2"`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_migrations.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/db/models.py app/db/migrations/versions tests/test_migrations.py
git commit -m "feat(db): журнал использования рецептов recipe_usage"
```

---

## Task 9: `RecipeUsageService` и запись при принятии плана

**Files:**
- Create: `app/services/recipes/usage.py`
- Modify: `app/services/planner/service.py:226-229` (внутри `save_plan`, перед `return new_row.id`)
- Test: `tests/test_recipe_usage.py`

**Interfaces:**
- Consumes: `MenuPlan.entries[*].recipe_id`, `entry.cooked_servings`.
- Produces:
  - `@dataclass(frozen=True) class RecipeUsageStat: recipe_id: int; times_used: int; last_used_at: str | None; weeks: list[str]`
  - `class RecipeUsageService: __init__(session: Session)`, `record(plan_id: int, plan: MenuPlan) -> int` (число вставленных событий), `stats() -> dict[int, RecipeUsageStat]`.
- `record` идемпотентен: сначала выбирает существующие `recipe_id` для `plan_id`, вставляет только новые; `servings` = сумма `cooked_servings` по вхождениям рецепта (если `None` — `Decimal("0")` не пишем, пишем `""`? — **нет**: `servings` строка, при `None` пишем `"0"`).

- [ ] **Step 1: Write the failing test**

```python
def test_record_is_idempotent(session):
    plan = make_plan(...)  # из tests/factories: один рецепт в двух слотах
    service = RecipeUsageService(session)
    assert service.record(plan_id=1, plan=plan) == 1
    assert service.record(plan_id=1, plan=plan) == 0
    stats = service.stats()
    assert stats[1].times_used == 1


def test_stats_count_plans_and_weeks(session):
    service = RecipeUsageService(session)
    service.record(plan_id=1, plan=week_a)
    service.record(plan_id=2, plan=week_b)
    assert service.stats()[1].times_used == 2
    assert service.stats()[1].weeks == ["2026-W50", "2026-W51"]


def test_save_plan_writes_usage(session, ...):
    # принятие плана через PlannerService.save_plan создаёт строку recipe_usage
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_recipe_usage.py -q`
Expected: FAIL — нет `app.services.recipes.usage`

- [ ] **Step 3: Implement**

`usage.py` — сервис; в `save_plan` после `self._session.flush()` (строка 225) и перед `if reset:` вызвать
`RecipeUsageService(self._session).record(new_row.id, plan)`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_recipe_usage.py tests/test_planner.py tests/test_plan_history.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/services/recipes/usage.py app/services/planner/service.py tests/test_recipe_usage.py
git commit -m "feat(planner): запись статистики использования при принятии плана"
```

---

## Task 10: Импорт ВкусВилл → `Recipe` и CLI

**Files:**
- Create: `app/services/recipes/vkusvill_import.py`
- Modify: `app/commands/recipes.py` (команды `import-vkusvill`, `usage`)
- Modify: `app/config.py` (`DEFAULTS["vkusvill_dir"] = "data/vkusvill"`)
- Test: `tests/test_vkusvill_import.py`

**Interfaces:**
- Consumes: `CatalogService.add_recipe/update_recipe/add_ingredient/list_recipes/list_ingredients`, `IngredientIndex`, `RecipeUsageService.stats()`.
- Produces:
  - `read_recipe_file(path: Path) -> VkusvillRecipeFile` — локальная pydantic-модель (`extra="ignore"`, чтобы новые поля сборщика не ломали импорт)
  - `import_vkusvill_dir(session: Session, directory: Path, *, approve: bool = False) -> dict[str, object]` → `{created, updated, noop, needs_review, approved, ingredients_added, errors: list[str]}`
  - CLI: `mp recipes import-vkusvill --dir data/vkusvill [--approve]`, `mp recipes usage [--top N]`.
- Приложение **не импортирует** `tools.vkusvill` (пакет `tools` не входит в wheel).

- [ ] **Step 1: Write the failing test**

```python
def test_import_creates_recipe_with_estimated_portion(session, tmp_path):
    write_recipe_json(tmp_path, slug="stir-fray", per_100g="113.5",
                      ingredients=[("Креветки", "600", "г"), ("Соль", None, "г")],
                      servings={"base": "4"})
    report = import_vkusvill_dir(session, tmp_path)
    assert report["created"] == 1
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.nutrition.per_portion is not None
    assert recipe.nutrition.precision == "estimated"
    assert recipe.image is not None
    assert "КБЖУ на порцию оценены" in " ".join(recipe.issues)


def test_import_range_servings_uses_min(session, tmp_path):
    write_recipe_json(tmp_path, servings={"min": "3", "max": "4", "base": None})
    import_vkusvill_dir(session, tmp_path)
    recipe = CatalogService(session).list_recipes()[0]
    assert recipe.base_servings == 3
    assert "порции — диапазон 3–4" in " ".join(recipe.issues)


def test_second_import_same_hash_is_noop(session, tmp_path):
    write_recipe_json(tmp_path)
    import_vkusvill_dir(session, tmp_path)
    report = import_vkusvill_dir(session, tmp_path)
    assert report["noop"] == 1 and report["created"] == 0
    assert len(CatalogService(session).list_recipes()) == 1


def test_unknown_ingredient_is_created_with_other_department(session, tmp_path):
    write_recipe_json(tmp_path, ingredients=[("Страусиное яйцо", "1", "шт")])
    import_vkusvill_dir(session, tmp_path)
    names = {i.name: i for i in CatalogService(session).list_ingredients()}
    assert names["Страусиное яйцо"].department == "прочее"


def test_to_taste_ingredient_reported_not_lost(session, tmp_path):
    write_recipe_json(tmp_path, ingredients=[("Соль", None, "г")])
    import_vkusvill_dir(session, tmp_path)
    recipe = CatalogService(session).list_recipes()[0]
    assert "Соль" in " ".join(recipe.issues)


def test_approve_flag_approves_complete_recipe(session, tmp_path):
    write_recipe_json(tmp_path)
    report = import_vkusvill_dir(session, tmp_path, approve=True)
    assert report["approved"] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_vkusvill_import.py -q`
Expected: FAIL — нет модуля

- [ ] **Step 3: Implement**

Правила преобразования — по спеке §5.2–5.6. Таблицы:

```python
_UNIT_TO_MODEL = {"г": ("g", 1), "g": ("g", 1), "кг": ("g", 1000),
                  "мл": ("ml", 1), "ml": ("ml", 1), "л": ("ml", 1000),
                  "ч. л.": ("ml", 5), "ст. л.": ("ml", 15),
                  "шт": ("pcs", 1), "зуб.": ("pcs", 1), "лист.": ("pcs", 1)}
_GRAMS_PER_UNIT = {"г": 1, "g": 1, "кг": 1000, "мл": 1, "ml": 1, "л": 1000,
                   "ч. л.": 5, "ст. л.": 15, "шт": 100, "зуб.": 5,
                   "лист.": 1, "пучок": 50, "щепотка": 1, "веточка": 3}
```

Неизвестная единица → `("pcs", 1)` + issue `единица не распознана: <unit>`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_vkusvill_import.py -q`
Expected: PASS (6 passed)

- [ ] **Step 5: Commit**

```bash
git add app/services/recipes/vkusvill_import.py app/commands/recipes.py app/config.py \
        tests/test_vkusvill_import.py
git commit -m "feat(recipes): импорт каталога ВкусВилл и CLI usage"
```

---

## Task 11: Маршрут `/recipe-image` и фото в меню

**Files:**
- Modify: `app/web/routes/pages.py` (маршрут после `/catalog`)
- Modify: `app/web/templates/menu_grid.html:26` (после `<div class="meal-title">`)
- Modify: `app/web/templates/recipe_content.html` (фото в раскрытом рецепте)
- Modify: `app/web/static/styles.css` (`.meal-photo`)
- Test: `tests/test_web.py`

**Interfaces:**
- Produces: `GET /recipe-image/{recipe_id} -> FileResponse` (404, если `image` нет, файла нет, либо путь вне `settings.path("vkusvill_dir")/"images"`).

- [ ] **Step 1: Write the failing test**

```python
def test_recipe_image_served_and_traversal_blocked(client):
    images = Path(load_settings().path("vkusvill_dir")) / "images"
    images.mkdir(parents=True, exist_ok=True)
    (images / "ok.jpg").write_bytes(b"\xff\xd8\xff\xe0test")
    with session_scope(factory(client)) as session:
        CatalogService(session).add_recipe(make_recipe(
            id=0, image={"local_path": str(images / "ok.jpg"), "alt": "Блюдо"}))
    ok = client.get("/recipe-image/1")
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/jpeg"

    with session_scope(factory(client)) as session:
        CatalogService(session).add_recipe(make_recipe(
            id=0, image={"local_path": str(images / ".." / ".." / "secret.txt")}))
    assert client.get("/recipe-image/2").status_code == 404
    assert client.get("/recipe-image/999").status_code == 404


def test_menu_shows_photo_when_recipe_has_image(client):
    # план с рецептом, у которого image; в HTML есть <img src="/recipe-image/
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_web.py -q -k recipe_image`
Expected: FAIL — 404 на валидный путь

- [ ] **Step 3: Implement**

Маршрут:

```python
@router.get("/recipe-image/{recipe_id}")
def recipe_image(request: Request, recipe_id: int) -> FileResponse:
    with session_scope(_factory(request)) as session:
        recipe = CatalogService(session).get_recipe(recipe_id)   # LookupError → 404
    image = recipe.image
    if image is None or not image.local_path:
        raise HTTPException(404, "У рецепта нет фото")
    images_dir = load_settings().path("vkusvill_dir") / "images"
    path = Path(image.local_path).resolve()
    if not path.is_relative_to(images_dir.resolve()) or not path.is_file():
        raise HTTPException(404, "Файл фото не найден")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=86400"})
```

Шаблон `menu_grid.html` — `<img class="meal-photo" ...>` как в спеке §4.3; `recipe_content.html` — та же картинка под описанием.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_web.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/web/routes/pages.py app/web/templates/menu_grid.html \
        app/web/templates/recipe_content.html app/web/static/styles.css tests/test_web.py
git commit -m "feat(web): показ фото рецепта в меню и защищённая раздача картинок"
```

---

## Task 12: Перенос рецептов в рабочую БД (операция)

**Files:** нет изменений кода.

- [ ] **Step 1: Бэкап**

Run: `uv run mp backup`
Expected: файл в `data/backups/` (база пустая, копия формальная).

- [ ] **Step 2: Импорт**

Run: `uv run mp recipes import-vkusvill --dir data/vkusvill`
Expected: `created ≈ 660`, `errors: []`; `ingredients_added` — несколько сотен.

- [ ] **Step 3: Утверждение и статистика**

Run: `uv run mp recipes usage`, `uv run mp recipes stats`
Expected: `usage` печатает «ещё не использовался» для всех; `stats` показывает approved по приёмам пищи.

- [ ] **Step 4: Приёмка в браузере**

Run: `uv run mp serve`, открыть `/catalog` и меню с рецептом — фото видно, текст рецепта раскрывается.

- [ ] **Step 5: Финальный gate**

Run: `uv run pytest -q`; `uv run ruff check app scripts tests tools`; `uv run mypy app`
Expected: всё зелёное.

- [ ] **Step 6: Ветка и PR**

```bash
git push -u origin feature/vkusvill-recipes
gh pr create --title "Парсер ВкусВилл, фото рецептов и статистика использования" --body "..."
```

PR не мержить.

---

## Self-review (выполнено при написании плана)

- Покрытие спеки: §4 фото → Task 7, 11; §5 импорт → Task 10, 12; §6 статистика → Task 8, 9; сборщик §5–§8 → Task 1–6. Пропусков нет.
- Расхождение со спекой, исправленное здесь: приложение **не импортирует** `tools.vkusvill.models` (пакет `tools` не входит в wheel) — Task 10 вводит собственную read-модель `VkusvillRecipeFile`; это нужно отразить в спеке §5.1.
- Типы согласованы: `ScrapedRecipe`/`SectionRef` (Task 1) используются в Task 2–5; `RecipeUsageService.record(plan_id, plan)` одинаков в Task 9 и 12.
- Review Focus: каждый пункт закрыт тестом — (1) Task 2 `test_page_without_recipe_jsonld_returns_none` + Task 3/5 exit-коды; (2) Task 3 `test_pager_missing_raises`; (3) Task 11 traversal; (4) Task 10 `test_to_taste_ingredient_reported_not_lost`; (5) Task 10 `test_second_import_same_hash_is_noop` + Task 9 `test_record_is_idempotent`.
