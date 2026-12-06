# Дизайн: парсер рецептов ВкусВилл (раздел «Много белка»)

Дата: 2026-12-06
Статус: на утверждении
Автор: разработчик + ассистент

## 1. Зачем

Нужен каталог белковых рецептов ВкусВилл (раздел `/media/recipes/mnogobelka/`) в
машиночитаемом виде: название, описание, порции, ингредиенты с количествами,
пищевая ценность, шаги, теги и основная картинка. Сбор — через реальный браузер,
запуск — вручную, отдельной командой, без участия веб-приложения и планировщика.

Цель — подготовить исходный материал (JSON) для последующего наполнения каталога
`Recipe` (см. `requirements/11-module-recipe-ingestion.md`). Автоматический импорт
в БД в этой итерации не делается.

Не-цели:

- импорт в каталог/БД и маппинг на `Ingredient.id`;
- работа без браузера как основной путь;
- скачивание картинок шагов, фото-галерей и продуктов;
- нормализация тегов в доменные `Meal`/`diet_tags` — теги сохраняются как есть;
- публикация собранных данных.

Анти-цели (считаем провалом, даже если код работает):

- обход капчи/защиты и любая попытка «прорваться» при 403/429;
- выдуманные значения: если сайт не дал количество, порцию, БЖУ — `null`, а не 0;
- тихая потеря рецептов: каждый сбой виден в отчёте;
- бесконечный/зацикленный обход пагинации.

## 2. Что известно про источник (проверено 2026-12-06)

- Раздел: `https://vkusvill.ru/media/recipes/mnogobelka/` (хлебные крошки:
  Журнал Щи → Рецепты → Особое питание → Много белка).
- Пагинация: `?PAGEN_1=N`, 28 страниц, по 24 карточки, последняя — 13. Всего ≈661
  карточка. Кнопка «Показать ещё 24» грузит те же страницы.
- **`?PAGEN_1=29` и `=30` отдают HTTP 200 с контентом первой страницы.** Поэтому
  «страница дала карточки» — не признак конца: стоп-условие только по максимуму
  номера страницы из пейджера.
- Карточки в списке: `div.VM_MediaTizerList__Item`, ссылка —
  `a.VM_MediaTizer__Url[href]`. В выдаче ровно одна карточка-статья
  (`/media/journal/chto-sest-vkusnogo-na-30-g-belka-…html`, `BlogPosting`).
- Замечание по опыту: серия из ~85 обычных HTTP-запросов с паузой 2 с
  закончилась блокировкой по IP. Отсюда обязательность браузера и пауз.
- Страница рецепта содержит JSON-LD `schema.org/Recipe`: `name`, `description`,
  `recipeYield`, `recipeIngredient`, `recipeInstructions` (`HowToStep.text`), `image`,
  `prepTime`/`cookTime`/`totalTime`, `nutrition` (на 100 г), `recipeCategory`,
  `aggregateRating`, `datePublished`.
- **Порции бывают диапазоном:** `recipeYield = "3–4"` (en-dash) и `"2-3"` (hyphen);
  у таких страниц виджет `data-base-portions` отсутствует (9 из 71 проверенных).
- **Коллекции — это блок `div.VM_RecipeLinks`, а не хлебные крошки.** У стир-фрая
  16 ссылок: Горячее, Простые рецепты, Морепродукты, Овощи, Креветки, На обед,
  На ужин, На сковороде, Брокколи, Много белка, Без сахара, Без орехов, Без лактозы,
  Без лука, Без яиц, Без горчицы, Азиатская кухня.
- Хлебные крошки карточки: `Журнал Щи → Рецепты → <категория> → <заголовок>`.
  Глубина категории бывает больше одной ступени (`Горячее → Рыба → Треска`).
  Заголовок в крошках не тег.
- Доп. HTML, которого нет в JSON-LD: блок ингредиентов с `data-base-quantity`
  и `data-base-portions` (две копии — десктопная и мобильная), блок
  «Пищевая ценность на 100 г», чипсы тегов `a.js-vm-detail-tag-btn` («Готовим»).
- `robots.txt`: `Crawl-delay: 2`, `Allow: /media/recipes/*?PAGEN`.
  Капча на сайте есть (`#captcha-container`) — нужен настоящий браузер и темп.

## 3. Решения (согласованы)

| Вопрос | Решение |
|---|---|
| Способ сбора | Playwright + Chromium, окно по флагу `--show` |
| Раскладка вывода | Файл на рецепт `recipes/<slug>.json` + общий `index.json` |
| Картинка | Скачивать локально в `images/<slug>.<ext>`, в JSON — `local_path` + `source_url` |
| Теги | `site` (чипсы) + `category` + `collections` (VM_RecipeLinks) + плоский `all` |
| Порции | `min`/`max` + `base` только при точном числе; диапазон — `base: null` |
| Playwright | `playwright==1.62.*` в группе `scraper` (совпадает с установленным chromium-1234) |
| Сырой HTML | Только с флагом `--keep-html`; `reparse` требует наличия `raw/` |

## 4. Варианты размещения и сбора

- **A. Внутри `app/ingestion`** — переиспользует `fetch.py`, `contracts.RawRecipe`,
  CLI `mp ingest`. Минус: тянет Playwright в основной пакет, ломает политику
  «httpx-вежливый скрапер» и требует правок контрактов ради разового сбора.
- **B. Отдельный модуль `tools/vkusvill/`** (выбран) — свои модели и своя команда
  `python -m tools.vkusvill`, Playwright в отдельной группе зависимостей.
  Плюс: нулевое влияние на приложение и его тесты; минус: дублирование части
  логики парсинга (осознанно — формат вывода другой, импорт в каталог будет
  отдельным шагом).
- **C. Playwright + перехват внутренних XHR** — данные те же, что в JSON-LD;
  сложнее и хрупче. Отклонён.

## 5. Структура кода

```text
tools/vkusvill/
  __init__.py        # docstring модуля
  __main__.py        # python -m tools.vkusvill
  cli.py             # Typer: scrape, reparse, index
  browser.py         # запуск Chromium, navigate, ответ/тело, ретраи, детект блокировки
  listing.py         # обход пагинации раздела → десктопные ссылки карточек
  parse.py           # чистые функции: HTML (bytes/str) → Pydantic-модели
  models.py          # ScrapedRecipe, IngredientLine, Nutrition, RecipeTags, Servings
  images.py          # скачивание основной картинки
  storage.py         # атомарная запись JSON, чтение/перестройка index.json
```

Плюс: группа зависимостей `scraper` в `pyproject.toml`
(`playwright==1.62.*`), обновление `uv.lock` в ветке, строки в `.gitignore`
(`data/vkusvill/`). `tools/` не попадает в wheel (`packages = ["app"]`).

## 6. Вывод

```text
data/vkusvill/
  index.json                  # сводка: счётчики, список рецептов, пропущенные карточки
  recipes/<slug>.json         # один рецепт — один файл
  images/<slug>.jpg           # основная картинка
  failures.json               # карточки со сбоями (если были)
  raw/<slug>.html             # только с --keep-html
```

`recipes/<slug>.json` (schema_version=1, числа — строками, как `Decimal` в проекте):

```json
{
  "schema_version": 1,
  "source": "vkusvill",
  "source_id": "5806502",
  "slug": "stir-fray-s-krevetkami-i-brokkoli",
  "url": "https://vkusvill.ru/media/recipes/stir-fray-s-krevetkami-i-brokkoli.html",
  "section": {"slug": "mnogobelka", "title": "Рецепты блюд с высоким содержанием белка",
              "url": "https://vkusvill.ru/media/recipes/mnogobelka/"},
  "fetched_at": "2026-12-06T18:00:00+00:00",
  "content_hash": "sha256:...",
  "title": "Стир-фрай с креветками и брокколи",
  "description": "Стир-фрай — это быстрая обжарка…",
  "author": "ВкусВилл",
  "published_at": "2026-11-30T10:00:21+03:00",
  "timing": {"prep_min": 15, "cook_min": null, "total_min": 15},
  "servings": {"min": "4", "max": "4", "base": "4", "unit_text": "порции",
               "source_text": "4 порции"},
  "ingredients": [
    {"name": "Креветки очищ.", "quantity_text": "600 г", "quantity": "600", "unit": "г"},
    {"name": "Соль", "quantity_text": "по вкусу", "quantity": null, "unit": null}
  ],
  "steps": [{"number": 1, "text": "Креветки и брокколи предварительно разморозьте…"}],
  "nutrition": {
    "basis": "per_100g",
    "calories_kcal": "113.5", "protein_g": "11.7", "fat_g": "5.6",
    "carbs_g": "4", "fiber_g": null,
    "source_text": {"calories": "113.5 ккал", "protein": "11.7 г", "fat": "5.6 г",
                    "carbs": "4 г", "fiber": null}
  },
  "tags": {
    "site": [{"name": "Готовим", "url": "https://vkusvill.ru/media/tags/gotovim/"}],
    "category": "Азиатская кухня",
    "collections": [
      {"name": "Горячее", "url": "https://vkusvill.ru/media/recipes/goryachee/"},
      {"name": "Много белка", "url": "https://vkusvill.ru/media/recipes/mnogobelka/"}
    ],
    "breadcrumbs": ["Рецепты", "Азиатская кухня"],
    "all": ["Готовим", "Азиатская кухня", "Горячее", "Много белка"]
  },
  "image": {"source_url": "https://vkusvill.ru/upload/resize/…_588x409x90_c.jpg",
            "local_path": "images/stir-fray-s-krevetkami-i-brokkoli.jpg",
            "width": 588, "height": 409},
  "rating": {"value": "5", "count": 1},
  "issues": []
}
```

Правила полей:

- **`servings`.** Точное число (`4`) → `min=max=base="4"`. Диапазон (`3–4`, `2-3`)
  → `min="3"`, `max="4"`, `base=null`, `source_text` как на сайте, плюс issue
  `servings_range`. Нет данных → все `null`. `unit_text` — из виджета
  («порции»); при его отсутствии `null`.
- **`tags.collections`** — `div.VM_RecipeLinks` в порядке страницы, с абсолютным
  URL. Это единственный полноценный источник коллекций/подборок.
- **`tags.category`** — `recipeCategory` из JSON-LD; не сверяется с крошками
  (глубина крошек бывает больше одной ступени, расхождение не является ошибкой).
- **`tags.breadcrumbs`** — крошки без «Журнал Щи» и без финального заголовка.
  Информативно; в `all` не попадает (иначе категория и подкатегории дублируются).- **`tags.all`** — `site` + `category` + `collections.name`, без повторов, порядок
  стабильный.
- **`issues`** — честный список расхождений (например, «HTML ингредиентов: 8,
  JSON-LD: 9», «количество не распознано», `servings_range`). Неизвестное — `null`.

`index.json`:

```json
{"schema_version": 1, "source": "vkusvill",
 "section": {"slug": "mnogobelka", "url": "…", "title": "…"},
 "generated_at": "…",
 "run": {"mode": "full", "started_at": "…", "cards_found": 661,
         "skipped": [{"url": "https://vkusvill.ru/media/journal/…html",
                      "reason": "not_a_recipe"}],
         "failed": []},
 "recipes_written": 660,
 "recipes": [{"slug": "…", "title": "…", "url": "…", "category": "…",
              "collections": ["…"], "servings_base": "4", "servings_max": "4",
              "file": "recipes/…json", "image_local": "images/…jpg", "issues": 0}]}
```

Про счётчики и перестройку:

- `run` принадлежит последнему запуску `scrape` и переживает `index`: команда
  `index` пересобирает только `recipes[]` и `recipes_written` из файлов, а `run`
  читает из прежнего `index.json`. Так `skipped` не теряется при resume и
  перестройке.
- `cards_found` — сколько карточек дал раздел в этом запуске (при `--limit` /
  `--max-pages` — сколько просмотрено, `run.mode = "partial"`).
- `recipes_written` — сколько файлов реально лежит в `recipes/`. Расхождение
  с `cards_found` объясняется `run.skipped` / `run.failed` либо отличием
  partial-запуска; обе причины видны в самом файле.
- **Один `--out` — один раздел.** Если в `index.json` лежит другой `section`,
  команда отказывается работать и предлагает `--out data/vkusvill/<section>`,
  чтобы не перетереть чужой индекс молча.

`listing.py` возвращает **все** уникальные ссылки карточек (без фильтра по URL);
классификация «рецепт / не рецепт» делается уже по содержимому страницы. Так
`not_a_recipe` означает ровно «скачали, JSON-LD `Recipe` нет», а `cards_found`
остаётся честным числом карточек раздела.

## 7. CLI

```powershell
uv sync --group scraper                       # поставит playwright==1.62.*
uv run python -m playwright install chromium  # только если браузера нужной ревизии нет

uv run python -m tools.vkusvill scrape                      # весь раздел
uv run python -m tools.vkusvill scrape --show               # с окном браузера
uv run python -m tools.vkusvill scrape --limit 10 --max-pages 1
uv run python -m tools.vkusvill scrape --no-images --force
uv run python -m tools.vkusvill scrape --keep-html          # + raw/<slug>.html
uv run python -m tools.vkusvill reparse                     # только при наличии raw/
uv run python -m tools.vkusvill index                       # перестроить index.json
```

Флаги `scrape`: `--out` (default `data/vkusvill`), `--section` (default URL раздела),
`--delay` (default 2.5 c, но не меньше 2 — `Crawl-delay`), `--max-pages`, `--limit`,
`--show`, `--headless/--no-headless`, `--no-images`, `--keep-html`, `--force`,
`--retries` (default 3).

Правила:

- **Resume:** существующий `recipes/<slug>.json` пропускается (кроме `--force`).
  Наличие `raw/<slug>.html` само по себе не означает «сделано».
- **Пагинация:** максимум страницы читается из пейджера на первой странице
  (последняя ссылка/«…»). Идём `?PAGEN_1=N` от 1 до этого максимума. Если максимум
  не читается — явная ошибка, прогон не начинается. Дополнительная страховка:
  страница, все ссылки которой уже видели, останавливает обход с предупреждением.
  Это защита от бесконечного повтора, а не основной контракт.
- **Одна карточка-статья** (нет JSON-LD `Recipe`) → в `index.json.skipped`
  с причиной `not_a_recipe`, не в `failures.json`, прогон продолжается.
- **Сбой одной карточки** (сеть, таймаут, битый HTML) → `failures.json`, прогон
  продолжается. `failures.json` перезаписывается каждым прогоном (это отчёт о
  текущем прогоне, не накопительный лог).
- **Блокировка** (403/429/страница-капча) — немедленная остановка с сообщением,
  без обхода и без смены UA.
- **Пейсинг:** пауза `--delay` между любыми запросами (страницы и картинки),
  один браузерный контекст, последовательно, без параллельных вкладок.

## 8. Разбор страницы

Канонический источник для парсинга и хеша — **тело HTTP-ответа** (сырые байты
`response.body()` после `page.goto`), а не пост-JS DOM `page.content()`: так
`content_hash` не дёргается от инжектированных скриптов/нонсов и совпадает с тем,
что пишется в `raw/`. Fallback: если тело ответа получить нельзя (редирект без
тела, бинарный поток) — `page.content().encode("utf-8")` и issue
`raw_body_unavailable`. `reparse` из `raw/<slug>.html` даёт тот же JSON (кроме
`fetched_at`, который переносится из старого файла или ставится текущим с флагом).

Порядок: JSON-LD `Recipe` как основа → HTML как уточнение и fallback.

- `name`/`description`/`author`/`datePublished` — JSON-LD, HTML-сущности
  раскрываются (`&nbsp;` → пробел).
- Ингредиенты: HTML-блок `js-media-ingredients-list` (десктопная копия; мобильную
  отбрасываем по равенству пар «имя+количество»), пары «имя» + `data-base-quantity`.
  Количество разбирается на `quantity`/`unit` регуляркой (`600 г`, `3 зуб.`,
  `2 ч. л.`, `1/2 стакана`); `по вкусу`, `щепотка`, нераспознанное — остаются
  только в `quantity_text`. Сверка с `recipeIngredient` из JSON-LD → расхождение
  в `issues`. **Fallback:** если HTML-блока нет вовсе (страницы с диапазоном
  порций в 9 из 71 проверенных страниц его всё же содержат, но полагаться на это
  нельзя), ингредиенты берутся из `recipeIngredient` разбором по первому `": "`
  (имя / количество), с issue `ingredients_from_jsonld`; тогда сверка счётчиков
  HTML↔JSON-LD не выполняется и issue о расхождении не ставится.
- Порции: `data-base-portions`, затем `recipeYield` (с разбором диапазонов
  `–`/`-`/`—`).
- Пищевая ценность: `nutrition` из JSON-LD, при отсутствии — блок
  «Пищевая ценность на 100 г». `basis` фиксируется как `per_100g`; иное основание
  сайтом не заявляется.
- Шаги: `recipeInstructions[].text`, нумерация по порядку.
- Теги: `a.js-vm-detail-tag-btn` → `site`; `recipeCategory` → `category`;
  `a.VM_RecipeLinks__Item` → `collections`; крошки из JSON-LD `BreadcrumbList`
  → `breadcrumbs` (без первого и последнего элемента).
  Картинки шагов и продуктов игнорируются.
- Картинка: `image` из JSON-LD (абсолютный URL), скачивается через браузерный
  контекст, расширение — по `content-type`. Ошибка картинки → рецепт сохраняется,
  `issues` + `image.local_path = null`.

## 9. Тесты и проверки

- `tests/test_vkusvill_parse.py` — только чистые функции, на синтетических
  HTML-фрагментах (без реального контента сайта, политика `11 §4`):
  разбор JSON-LD; диапазон `3–4` → `min/max`, `base=null`, issue; точное число →
  `base`; дедупликация мобильной/десктопной копии ингредиентов; разбор количеств;
  fallback пищевой ценности на HTML; `VM_RecipeLinks` → `collections`;
  крошки без заголовка; `null` вместо догадок; `issues` при расхождении.
- `tests/test_vkusvill_listing.py` — разбор пейджера (максимум страницы), отказ при
  нечитаемом пейджере, дедупликация ссылок, фильтр `/media/recipes/`.
- `tests/test_vkusvill_storage.py` — атомарная запись, rebuild `index.json`,
  resume-пропуск готовых файлов, `skipped` для не-рецепта.
- Браузер в тестах не запускается (сетевой код — под `forbid_live_http`),
  CLI проверяется на уровне функций.
- Gate: `uv run pytest -q`, `uv run ruff check app scripts tests tools`,
  `uv run mypy app`; `uv run mypy tools` — если проходит без ослаблений.
- Приёмка на живом сайте: `scrape --limit 5` → 5 JSON + 5 картинок + `index.json`,
  затем полный прогон с `--delay 2.5`; один прогон с `--keep-html` и `reparse`
  проверяет совпадение JSON.

## 10. Что остаётся на усмотрение исполнителя

- Точная регулярка разбора количеств и список «нечисловых» единиц.
- Формат `content_hash` (`sha256:<hex>` по телу ответа/`raw`).
- Как именно чистится дубль мобильного блока ингредиентов.
- Разбиение кода между `listing.py` и `browser.py`.
- Как сообщать о нечитаемом пейджере (исключение vs код возврата CLI).
