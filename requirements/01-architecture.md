# 01. Архитектура — редакция 3

## 1. Простая предметная модель

Основная сущность Recipe. Ingredient и Tool — справочники, на которые ссылается рецепт.
Анкета формирует MenuRequest. Генератор выбирает рецепты, порции и масштабы готовки;
список продуктов рассчитывается по меню. MenuPlan сохраняет полный снимок результата.
Необязательный ценовой расчёт и архивные котировки — отдельный модуль, который
порождает BasketQuote и PriceSnapshot, но не участвует в генерации обычного меню.

```mermaid
flowchart LR
  Site[Сайт] --> Parser[Отдельный парсер]
  Parser --> Import[Общий формат импорта]
  Manual[Ручной рецепт] --> Catalog[Каталог Recipe]
  Import --> Catalog
  Profile[Настройки семьи] --> Request[MenuRequest периода]
  Catalog --> Filter[Фильтр по ответам]
  Request --> Filter
  Filter --> Planner[Подбор рецептов и порций]
  Request --> Planner
  Planner --> ShoppingList[Список продуктов: количества]
  ShoppingList --> Validate[Проверка меню]
  Planner --> Validate
  Validate --> Plan[Снимок MenuPlan]
  Plan --> Output[Веб / список / PDF]
  Costs[Отдельно: CostService] -.-> Prices[Снимок цен]
  Prices -.-> Quote[Котировка по магазину]
  Plan --> Costs
  Quote -.-> Revision[Новая ревизия по явному вызову]
```

Модули работают в одном локальном приложении; парсер доступен отдельной CLI-командой.
Каждый элемент меню представляет одну свежую готовку на один приём. Ценовой модуль
на схеме показан пунктиром: он не является обязательным шагом основного процесса.

## 2. Модули

| Модуль | Ответственность |
|---|---|
| ingestion | Получить и разобрать источник, экспортировать RawRecipe |
| recipes | Справочники, карточка Recipe, проверка и поиск по параметрам |
| profile | Профиль семьи, анкета периода, полный MenuRequest на 7/31 день |
| planner | Фильтрация, порции, настраиваемые приёмы/перекусы, общий валидатор |
| shopping | Чистый расчёт потребности и списка продуктов без цен |
| prices | Отдельный модуль стоимости: поиск магазина через MCP, сопоставления, снимки цен, котировка |
| report | Представление снимка меню и списка продуктов, без бизнес-формул |

Путь импорта не зависит от анкеты и магазина. Recipe не содержит актуальную цену.
Источники скрыты за адаптерами. Веб/CLI обращаются к тем же функциям ядра. Основной
планировщик не вызывает ценовой модуль: `PlannerService` сохраняет `price_snapshot=null`
и `basket_quote=null`, а стоимость считает только `CostService`.

## 3. Контракты и порты

Контракты в app/services/contracts.py; импортёр использует RawRecipe из общего формата.
Порты в app/services/interfaces.py:

```python
class RecipeParser(Protocol):
    def parse(self, artifact: SourceArtifact) -> RawRecipe: ...

class PriceSource(Protocol):
    async def resolve_stores(self, location: LocationQuery) -> list[StoreContext]: ...
    async def search(self, store: StoreContext, query: str) -> list[StoreProduct]: ...
    async def observe(self, store: StoreContext, product: StoreProduct,
                      loyalty: bool) -> PriceObservation: ...

def filter_recipes(recipes: list[Recipe], request: MenuRequest) -> CandidateSet: ...
def quote(needs: list[IngredientNeed], prices: PriceSnapshot,
          policy: QuotePolicy) -> BasketQuote: ...
def validate_menu(menu: MenuDraft | MenuPlan, request: MenuRequest) -> ValidationResult: ...
def render_pdf(menu: MenuDraft | MenuPlan, path: Path) -> Path: ...
```

Анкета и каталог доступны офлайн. Генерация работает на готовых снимках без сетевых
запросов. Актуализация цен — отдельное явное действие ценового модуля; она не требуется
для основного меню.

## 4. Стек и структура

Python 3.12; FastAPI/Jinja2/HTMX, Typer, SQLAlchemy/Alembic, Pydantic, httpx/mcp,
HTML-парсер, WeasyPrint. Совместимые версии фиксировать после пробы на Windows.
Нет обязательных LLM, PuLP, Node-сборки и сложной очереди заданий.

```text
app/
  main.py  cli.py  config.py
  db/models.py  db/session.py  db/migrations/
  ingestion/fetch.py  sources/food_ru.py  export.py
  services/contracts.py  interfaces.py
  services/recipes/  profile/  prices/  planner/  shopping/  report/
  web/routes/  web/templates/  web/static/
data/raw/  imports/  seed/  source-checks/  backups/
out/  tests/  docs/
pyproject.toml  uv.lock  config.toml
```

Документы сейчас в корне; задания используют реальный каталог документов. Перенос в docs/
допустим с одновременным исправлением ссылок. Секреты в .env только при необходимости API;
номер карты лояльности и аккаунт не запрашивать без доказанной необходимости протокола.

## 5. Хранение и устойчивость

SQLite WAL, foreign_keys=ON, busy_timeout. Хранятся карточки рецептов и снимки запросов,
меню; ценовые наблюдения и снимки относятся к необязательному ценовому расчёту.
Нет дублирующих таблиц партий, элементов меню и сумм корзины: снимок MenuPlan
является источником правды. Галочки покупок отдельно и не меняют сохранённую сумму.
Принятый снимок не редактируется; замена или явная переоценка создаёт ревизию.

Детерминизм: MenuRequest + набор Recipe + история повторов + seed + версия алгоритма;
для ценового расчёта добавляется PriceSnapshot. Текущие цены/карточки не влияют на
чтение старого меню и PDF. Профиль — только значения по умолчанию для новой анкеты, не
живая ссылка старого периода; актуальная семья накладывается на каждый новый расчёт,
а принятый снимок сохраняет прежние значения.

mp backup использует sqlite3.Connection.backup, хранит последние 8 успешных копий.
Перед миграцией существующей БД — backup. Миграция `71d3b6a849c2` записывает явный
период и `schema_version=3` в старые анкеты без перезаписи снимков меню; её `downgrade()`
требует восстановления копии, созданной перед миграцией. Restore при остановленном
приложении: SQLite Online Backup API, integrity_check, сохранение текущей базы и проверка
данных. Не копировать только работающий .db в WAL как способ резервирования.

## 6. Запуск, сеть и проверки

mp serve — один локальный процесс 127.0.0.1. Генерация и PDF не блокируют веб-запросы.
Проверка свежести цен и обновление относятся к ценовому модулю и не влияют на обычное
меню: обновление наблюдений не пересчитывает принятое меню. Фоновое расписание
необязательно; при выключенном приложении обновления не обещаются.

HTTP: таймаут 15 с, до трёх попыток безопасного чтения и общий deadline. Парсер —
один запрос одновременно с паузой ≥2 с или строже по источнику; 403/429/капча — остановка.
MCP list_tools проверяет реальные схемы адаптера; произвольные аргументы не угадываются.

Автотесты офлайн; mp sources check и mp prices probe — отдельные live-команды.
Проверки: обе формы КБЖУ, фильтр инструментов, ограничения, порции на 7/31 день,
потребность и список продуктов, домашние продукты, периоды и миграция, версии 1/2/3,
ценовой модуль (упаковки, цены по карте, резерв бюджета), история и неполный черновик.
