# 01. Архитектура — редакция 3

## 1. Простая предметная модель

Основная сущность Recipe. Ingredient и Tool — справочники, на которые ссылается рецепт.
Опрос формирует MenuRequest. Генератор выбирает рецепты, порции и масштабы готовки;
калькулятор формирует покупку. MenuPlan сохраняет полный снимок результата.

```mermaid
flowchart LR
  Site[Сайт] --> Parser[Отдельный парсер]
  Parser --> Import[Общий формат импорта]
  Manual[Ручной рецепт] --> Catalog[Каталог Recipe]
  Import --> Catalog
  Survey[Опрос семьи] --> Request[MenuRequest]
  Catalog --> Filter[Фильтр по ответам]
  Request --> Filter
  Filter --> Planner[Подбор рецептов и порций]
  Request --> Planner
  Lenta[Лента MCP: ближайшая точка и цены по карте] --> Prices[Снимок цен]
  Prices --> Shopping[Расчёт недостающей покупки]
  Planner --> Shopping
  Shopping --> Validate[Проверка меню]
  Planner --> Validate
  Validate --> Plan[Снимок MenuPlan]
  Plan --> Output[Веб / список / PDF]
```

Модули работают в одном локальном приложении; парсер доступен отдельной CLI-командой.
Каждый элемент меню представляет одну свежую готовку на один приём.

## 2. Модули

| Модуль | Ответственность |
|---|---|
| ingestion | Получить и разобрать источник, экспортировать RawRecipe |
| recipes | Справочники, карточка Recipe, проверка и поиск по параметрам |
| profile | Профиль, опрос, полный MenuRequest недели |
| prices | Поиск магазина через MCP, сопоставления товаров, наблюдения цен по карте |
| planner | Фильтрация, порции, 21 элемент меню, общая проверка ограничений |
| shopping | Чистый расчёт упаковок, отметки «есть дома», бюджет |
| report | Представление снимка меню и закупки, без бизнес-формул |

Путь импорта не зависит от опроса и магазина. Рецепт не содержит актуальную цену.
Источники скрыты за адаптерами. Веб/CLI обращаются к тем же функциям ядра.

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

Опрос и каталог доступны офлайн. Генерация работает на готовых снимках без сетевых
запросов внутри поиска. Актуализация цен — отдельное действие до поиска.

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
цен, меню. Нет дублирующих таблиц партий, элементов меню и сумм корзины: снимок MenuPlan
является источником правды. Галочки покупок отдельно и не меняют первоначальный бюджет.
Принятый снимок не редактируется; замена или новая оценка создаёт ревизию.

Детерминизм: MenuRequest + набор Recipe + PriceSnapshot + история повторов + seed +
версия алгоритма. Текущие цены/карточки не влияют на чтение старого меню и PDF.
Профиль — только значения по умолчанию для нового опроса, не живая ссылка старой недели.

mp backup использует sqlite3.Connection.backup, хранит последние 8 успешных копий.
Перед миграцией существующей БД — backup. Restore при остановленном приложении:
проверка integrity_check, сохранение текущей базы, восстановление и проверка данных.
Не копировать только работающий .db в WAL как способ резервирования.

## 6. Запуск, сеть и проверки

mp serve — один локальный процесс 127.0.0.1. Генерация и PDF не блокируют веб-запросы.
Проверка свежести цен при открытии анкеты; обновление явной кнопкой. Фоновое расписание
не условие первого работающего цикла; добавляется в финальном этапе, не меняет принятое меню.
При выключенном приложении обновления не обещаются.

HTTP: таймаут 15 с, до трёх попыток безопасного чтения и общий deadline. Парсер —
один запрос одновременно с паузой ≥2 с или строже по источнику; 403/429/капча — остановка.
MCP list_tools проверяет реальные схемы адаптера; произвольные аргументы не угадываются.

Автотесты офлайн; mp sources check и mp prices probe — отдельные live-команды.
Проверки: обе формы КБЖУ, фильтр инструментов, ограничения, порции, общие упаковки,
домашние продукты, цены по карте, резерв бюджета, история и неполный черновик.
