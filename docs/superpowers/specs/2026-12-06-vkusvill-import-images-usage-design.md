# Дизайн: фото рецептов, импорт каталога ВкусВилл и статистика использования

Дата: 2026-12-06
Статус: на утверждении
Отношение к первому дизайну: продолжение
`2026-12-06-vkusvill-recipe-scraper-design.md` (сборщик пишет JSON — эта часть
читает его и меняет приложение).

## 1. Зачем

Три связанные доработки после того, как парсер соберёт рецепты:

1. У рецептов появляется **фото**, и оно видно в сгенерированном меню при
   раскрытии рецепта.
2. Собранные рецепты **переносятся в рабочую БД** и используются планировщиком.
3. У каждого рецепта есть **статистика использования**: сколько раз попадал в
   принятое меню, когда в последний раз, в каких неделях.

Не-цели:

- галереи, фото шагов и фото продуктов;
- редактирование фото в UI (только показ);
- публикация данных ВкусВилл;
- пересчёт БЖУ по базе ингредиентов (оценка только по граммовкам самого рецепта).

Анти-цели:

- выдуманные числа: оценка КБЖУ помечается `precision="estimated"` и попадает в
  `issues`; рецепт без граммовок не получает догадку;
- тихая потеря рецептов при импорте: отчёт по каждому файлу;
- сломанные старые снапшоты меню: `schema_version` читает 1/2, не переписывает.

## 2. Что известно (проверено в коде)

- `Recipe` не содержит поля изображения; `RecipeSnapshot` встраивает `Recipe`
  целиком, значит фото в меню появится автоматически, если добавить поле в
  `Recipe` — снапшот уже в плане.
- Планировщик берёт **только `approved`** (`planner/filtering.py` →
  `not_approved`), а `Recipe.approval_issues()` требует `nutrition.per_portion`.
  Сайт даёт БЖУ **только на 100 г** → без отдельного шага импортированные
  рецепты в меню не попадут.
- `data/mp.db` пуста: 0 рецептов, 0 ингредиентов, 0 инструментов.
- `Doc` (`extra="forbid"`) — добавление поля в контракт ломает чтение старых
  документов только если поле обязательное; новые поля делаем опциональными с
  `default=None`, старые JSON читаются.
- `PlanRow.snapshot_json` содержит `entries` со всеми `recipe_id`, но отдельного
  журнала использования нет.
- Миграции — Alembic в `app/db/migrations/versions/`, стиль: докстринг + `upgrade`
  + `downgrade` (или явный `RuntimeError` для необратимых).
- Статика раздаётся из `app/web/static/` через `app.mount("/static", ...)`.

## 3. Решения (согласованы)

| Вопрос | Решение |
|---|---|
| КБЖУ на порцию при импорте | оценка: `per_100g × (сумма граммовок / порции)`, `precision="estimated"`, `issues` |
| Новые ингредиенты | автосоздание, `department="прочее"`, единица из строки |
| Статистика использования | таблица-журнал `recipe_usage` (событие = рецепт в принятом плане) |

## 4. Часть 1. Фото рецепта

### 4.1 Контракт

`Recipe.image` — новый опциональный документ:

```python
class RecipeImage(Doc):
    source_url: str | None = None      # https://vkusvill.ru/...
    local_path: str | None = None      # data/vkusvill/images/<slug>.jpg
    alt: str | None = None
```

`Recipe.image: RecipeImage | None = None`. Поле опциональное → старые JSON
(schema_version 1/2) читаются без правок, новые рецепты пишутся с ним.
`schema_version` рецепта поднимать не нужно: `Doc` не требует всех полей,
но по правилам проекта новые анкеты/меню — версия 3; рецепты остаются 2,
потому что структура только расширена опциональным полем.

### 4.2 Доставка картинки в веб

Картинки лежат вне пакета (`data/vkusvill/images/`). Чтобы не копировать их в
репозиторий, добавляем маршрут-раздатчик:

```python
@router.get("/recipe-image/{recipe_id}")
def recipe_image(request: Request, recipe_id: int) -> FileResponse: ...
```

- берёт `RecipeImage.local_path` из `CatalogService.get_recipe(recipe_id)`;
- путь нормализуется и проверяется, что он внутри `data/vkusvill/images/`
  (`Path.resolve().is_relative_to(images_dir)`) — иначе 404;
- `FileResponse` с `Cache-Control: private, max-age=86400`;
- если файла нет или поля нет — 404 (шаблон показывает заглушку).

Альтернатива «копировать в static» отклонена: дублирование 660 файлов и мусор в
git. Альтернатива «внешний URL на vkusvill.ru» отклонена: ломается офлайн и
зависит от чужого хостинга.

### 4.3 Показ в меню

`app/web/templates/menu_grid.html`: в `article.meal-slot` перед заголовком

```html
{% if snapshot.recipe.image %}<img class="meal-photo" src="/recipe-image/{{ snapshot.recipe.id }}"
  alt="{{ snapshot.recipe.image.alt or snapshot.recipe.title_ru }}" loading="lazy" width="320" height="200">{% endif %}
```

Плюс строка стилей `.meal-photo { width:100%; max-width:320px; height:auto;
border-radius:12px; display:block; margin-bottom:6px; }` в
`app/web/static/styles.css`. В PDF (`report/templates/plan.html`) фото **не**
добавляем — вне рамок задачи и удорожает вёрстку.

Старые снапшоты: `recipe.image = None` → блок не рендерится, регрессий нет.

## 5. Часть 2. Импорт каталога ВкусВилл в БД

### 5.1 Откуда читаем

Новая CLI-команда в `app/commands/recipes.py`:

```powershell
uv run mp recipes import-vkusvill --dir data/vkusvill
```

Читает `index.json` + `recipes/*.json`. Приложение **не импортирует
`tools/vkusvill/models.py`**: пакет `tools` не входит в wheel
(`packages = ["app"]`), поэтому в `vkusvill_import.py` живёт собственная
read-модель `VkusvillRecipeFile` с `extra="ignore"` — новые поля сборщика не
ломают импорт, а зависимость приложения от `tools` не появляется.

### 5.2 Преобразование ScrapedRecipe → Recipe

| Поле ScrapedRecipe | Поле Recipe |
|---|---|
| `title` | `title_ru` |
| `description` | `description` |
| `steps[].text` | `steps` |
| `ingredients[].name/quantity/unit` | `RecipeIngredient` (см. ниже) |
| `servings.base` / `min` | `base_servings` (при диапазоне — `min`, `issues` «порции — диапазон 3–4») |
| `nutrition` (per_100g) | `RecipeNutrition.per_100g` + **оценка** `per_portion` |
| `tags.all` | `metadata.tags` |
| `tags.collections` → «На завтрак/обед/ужин» | `metadata.meal_types` (см. 5.4) |
| `timing.total_min` | `metadata.total_min` |
| `image` | `Recipe.image` |
| `source_id`, `url`, `content_hash`, `fetched_at` | `SourceRef(source="vkusvill", …)` |

Идентичность рецепта — `(source="vkusvill", source_id)`; повторный импорт того
же `content_hash` — no-op (как в `importer.py`), изменённый — новая ревизия.

### 5.3 Ингредиенты

- Количество: `g`/`ml` → как есть; `шт`/`зуб.`/`ч. л.`/`ст. л.` → приводим к
  `g` через явную таблицу плотности/массы штуки, которую **пишем в
  `source_notes`**; чего нет в таблице — ингредиент попадает как `pcs`/`ml` без
  пересчёта, а не выбрасывается.
- Имя ищется через существующий `IngredientIndex` (name + aliases).
- Не найдено → создаём `Ingredient(name=..., unit=..., department="прочее",
  aliases=[], source_notes="Создан импортом vkusvill")`. Имя чистится: `&nbsp;`
  раскрыт, регистр сохраняется, дубли в пределах рецепта суммируются (как в
  `bundle._ingredients`).

Реализация — отдельный модуль `app/services/recipes/vkusvill_import.py`
(не трогает общий `importer.py`, у которого другая входная модель `RawRecipe`).

### 5.4 КБЖУ на порцию (оценка)

```
grams = сумма quantity по ингредиентам рецепта в g (+ ml по 1 г/мл)
if grams and servings:
    per_portion = per_100g.scaled(grams / 100 / servings)
    precision = "estimated"
    issues += "КБЖУ на порцию оценены по сумме граммовок"
    source_notes += формула
else:
    per_portion = None  → needs_review, в меню не попадёт
```

`approval_issues()` тогда пройдёт, и рецепт можно утверждать. `per_100g`
остаётся исходным (`precision="estimated"` — общий флаг для пары).

### 5.5 Приёмы пищи

Сайт не даёт приём пищи напрямую. Берём только явные коллекции «На завтрак»,
«На обед», «На ужин» (в `VM_RecipeLinks` они есть). Нет ни одной → `meal_types=[]`
(«доступен для любого приёма» по `Recipe.meals`), `primary_meal=None`. Ничего не
придумываем: завтрак по названию «сырники» — не доказательство.

### 5.6 Статус после импорта

- оценка КБЖУ удалась и ингредиенты/шаги есть → `status="needs_review"` с пустым
  `approval_issues()`; команда `--approve` утверждает такие карточки пачкой;
- без граммовок или без шагов → остаётся `needs_review` с issues.

### 5.7 Отчёт

Печатает `{created, updated, noop, needs_review, approved, ingredients_added,
errors}` и список файлов с ошибками. Ошибка одного файла не отменяет остальные.

## 6. Часть 3. Статистика использования

### 6.1 Модель

```python
class RecipeUsageRow(Base):
    __tablename__ = "recipe_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(Integer, ForeignKey("recipes.id"), nullable=False)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("plans.id"), nullable=False)
    week_key: Mapped[str] = mapped_column(Text, nullable=False)
    used_at: Mapped[str] = mapped_column(Text, nullable=False)   # ISO UTC
    servings: Mapped[str] = mapped_column(Text, nullable=False)  # Decimal строкой
    __table_args__ = (
        UniqueConstraint("plan_id", "recipe_id"),   # один рецепт в плане = одно событие
        Index("idx_usage_recipe", "recipe_id", "used_at"),
    )
```

Миграция `add_recipe_usage` (revision после `71d3b6a849c2`), `downgrade` —
`drop_table`.

Почему не колонка-счётчик в `recipes`: правило проекта «ORM-строки — конверты,
истина в JSON», и история (какие недели) нужнее голого числа.

### 6.2 Когда пишем

`PlannerService.save_plan` — в той же транзакции, где план становится
`accepted`. Для каждого уникального `recipe_id` из `plan.entries` пишем событие:

```python
RecipeUsageService(self._session).record(plan_id=new_row.id, plan=plan)
```

Идемпотентность: `UniqueConstraint("plan_id","recipe_id")` — повторный вызов
`save_plan` для того же плана не удвоит. При откате транзакции события не
появятся (пишем внутри `begin_nested`, до `return`).

Замены в меню (`replace_entry`) создают новый план — событие появится только
когда план принят, что и есть «использование».

### 6.3 Чтение

`RecipeUsageService.stats() -> dict[int, RecipeUsage]`:
`{recipe_id, times_used, last_used_at, weeks[]}` одним `GROUP BY` запросом.

Показ:
- CLI `uv run mp recipes usage [--top N]` — таблица «рецепт / раз / последний раз»;
- веб `/catalog`: у каждого рецепта строка «Использован N раз, последний — …»
  (если 0 — «ещё не использовался»).

Снапшоты меню не меняются: статистика — отдельная проекция, не часть `MenuPlan`.

## 7. Порядок выполнения (один заход, отдельные шаги)

1. Парсер `tools/vkusvill` по первому дизайну + тесты.
2. `scrape` полного раздела в `data/vkusvill`.
3. Контракт `RecipeImage`, миграция `recipe_usage`, `RecipeUsageService`,
   запись в `save_plan`, `vkusvill_import.py`, CLI `import-vkusvill`/`usage`,
   маршрут `/recipe-image`, шаблон и CSS.
4. `uv run mp recipes import-vkusvill --dir data/vkusvill --approve` на пустую
   `data/mp.db` (после бэкапа; база пустая, бэкап тривиален).
5. Приёмка: тесты, ruff, mypy, скриншот меню с фото, вывод `usage`.

## 8. Тесты

- `tests/test_vkusvill_import.py` — преобразование модели в `Recipe`:
  оценка КБЖУ, диапазон порций, автосоздание ингредиентов, повторы,
  no-op по hash, `issues` при отсутствии граммовок.
- `tests/test_recipe_usage.py` — запись при `save_plan`, идемпотентность,
  агрегаты `stats()`, отсутствие событий у непринятого черновика.
- `tests/test_recipe_image.py` — маршрут отдаёт файл, 404 при отсутствии поля,
  404 при попытке выйти за пределы каталога (`../`).
- Обновить `tests/test_pages_*` (если есть) на наличие `<img>` для рецепта с фото.
- Gate: `pytest -q`, `ruff check app scripts tests tools`, `mypy app`.

## 9. Риски

- **Оценка КБЖУ** даёт заметную ошибку на супах/салатах; помечена
  `precision="estimated"` и `issues`, не выдаётся за данные сайта.
- **Маппинг штук/ложек в граммы** — приближение; таблица фиксируется в коде и
  дублируется в `source_notes` каждого рецепта.
- **Блокировка сайта**: полный прогон идёт с паузой 2.5 с (~30 мин); при 403 —
  остановка, повторный запуск продолжит по resume.
- **Объём БД**: ~660 рецептов + ингредиенты — единицы мегабайт, риска нет.
