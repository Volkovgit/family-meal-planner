# 11. Независимый парсер рецептов — редакция 3

Парсер — модуль app/ingestion с собственными CLI-командами. Он получает исходные
страницы, извлекает поля и экспортирует общий формат импорта. Не зависит от опроса,
цен, меню или запущенного веб-приложения. Каталог работает и без него через ручной ввод.
RawRecipe — технический DTO частично извлечённой карточки, не вторая предметная сущность.

## 1. Первый адаптер

food.ru — первый кандидат. Цель импорта — 60 различных пригодных Recipe, по 20
primary_meal завтрак/обед/ужин. Для достижения квот можно обработать больше кандидатов;
число скачанных страниц не равно числу утверждённых карточек.

В M0 на 3–6 разных карточках проверить доступ/условия, HTML/JSON-LD/встроенные данные:
название, ингредиенты/количества, базовые порции, массу готового выхода/порции,
КБЖУ с основанием, инструменты, шаги, приём пищи, время. Результат с датой —
data/source-checks/food_ru.md. Отсутствие сведений об инструментах или готовой массе
не заполнять догадкой; каталог может дополнить их вручную с основанием.

При предыдущей проверке образец
https://food.ru/recipes/182995-ovsianaia-kasha-1691871784 содержал граммовки и КБЖУ
на 100 г сырых продуктов, но в текстовом представлении не было числа порций.
Это не подтверждает пригодность всех полей новой модели. robots.txt тогда не получен,
в подвале было ограничение использования; условия способа импорта проверяются отдельно.
Не выдавать пробу страницы за завершённую массовую загрузку или подтверждение готового выхода.

## 2. Процесс

```text
manifest URL + meal hint → fetch → локальный артефакт → parse → JSONL RawRecipe
  → каталог Recipe → сопоставить Ingredient/Tool → проверить/дополнить → approved
```

URL-manifest небольшой, отобран по нужным приёмам; глубокий обход сайта не нужен.
Приоритет структурированных данных только после проверки их смысла; HTML-fallback
изолирован в адаптере. Разные положения переключателя порций не смешиваются.
Расхождение HTML и структурированных данных создаёт issue.

## 3. Общий формат импорта

SourceArtifact: schema_version, source, source_id, url, fetched_at, content_hash,
parser_version, content_type, http_status, local_path.

RawRecipe: schema_version, source, source_id, url, fetched_at, content_hash,
parser_version, artifact_path, title_ru, ingredients_raw, tools_raw, steps_raw,
servings_raw, cooked_yield_g_raw, portion_weight_g_raw, nutrition_raw, metadata_raw, issues.

IngredientRaw: name, quantity_text, unit_text, grams_equivalent_text, optional,
group, original_display. ToolsRaw — названия и место явного упоминания, либо null.
NutritionRaw: values={kcal,protein_g,fat_g,carbs_g}, basis (per_100g_raw/per_100g_cooked/
per_portion/per_recipe/unknown), basis_text, reference_mass_g, reference_servings.
Источник может дать несколько записей NutritionRaw; все основания сохраняются.
MetadataRaw: meal_hints, tags, total_min_raw, active_min_raw, allergens_raw, diet_hints.

Неизвестные значения — null с исходным текстом/issue. Парсер не выдумывает Tool.id,
Ingredient.id, выход блюда, скидку, норму питания или статус approved. Его результат
можно просмотреть и повторно импортировать офлайн. Сопоставление/проверка — каталог.

## 4. Повторяемость и доступ

Один source_id — одна карточка, canonical URL без tracking-параметров. Тот же hash —
no-op, изменившийся исходник создаёт новую редакцию после проверки затронутых полей.
manual_overrides не затираются. Resume не перекачивает успешное без необходимости.
Сбой одного parse сохраняет остальные карточки, отчёт перечисляет ошибки и дефицит.

Один запрос одновременно, пауза ≥2 с или строже по источнику, timeout/ретраи по `01`.
403/429/капча — остановить источник, без обхода. Сырые карточки/фотографии локальны,
не публикуются автоматически; реальные fixtures только после проверки условий их использования.
Независимые synthetic fixtures помечены и не закрывают реальную квоту каталога.

## 5. Команды и приёмка M4

```powershell
uv run mp sources check --source food_ru
uv run mp sources check --source medlineplus
uv run mp ingest fetch --source food_ru --manifest data/seed/food_ru_urls.yaml [--force]
uv run mp ingest parse --source food_ru --from data/raw/food_ru/ --out data/imports/food_ru.jsonl
uv run mp ingest run --source food_ru --manifest data/seed/food_ru_urls.yaml --target-per-meal 20
uv run mp ingest report --source food_ru
uv run mp recipes import --file data/imports/food_ru.jsonl
```

Парсер знает источники `food_ru` и `medlineplus`. `--manifest` и `--from` должны указывать
на существующие пути; `--target-per-meal` по умолчанию 20. Run не подтверждает сомнительные
поля автоматически: проверка и `mp recipes approve` — отдельно. Приёмка: fetch/parse/export
независимы от профиля, меню и цен; повторный импорт безопасен, ручные правки переживают
обновление, квоты считаются по approved с калорийностью готовой порции (полные КБЖУ и
инструменты желательны, но не обязательны для карточки — см. `02`). Проверить дроби/меры,
сырое/готовое основание, неизвестную массу, инструменты, порядок шагов, конфликты
источника, дубликаты и resume. Live-импорт и офлайн-парсер принимаются отдельно.
