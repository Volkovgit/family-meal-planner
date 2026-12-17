# Repository Guidelines

## Project Overview

«Семейный планировщик питания» — локальное однопроцессное приложение (Python 3.12): настройки семьи → генерация меню на 7 или ровно 31 день → список покупок → PDF. Работает только на loopback (`http://127.0.0.1:8000`). Расчёт цен — отдельный модуль, вызывается явно; основной планировщик работает без цен. Спецификации — `requirements/NN-*.md` (на русском); доменный язык проекта — русский: docstrings, логи, UI-строки, сообщения об ошибках.

## Architecture & Data Flow

Монолит: FastAPI + Jinja2 (server-rendered, без JS-фреймворка), SQLite через SQLAlchemy 2.0 + Alembic, контракты Pydantic v2, CLI на Typer, PDF через WeasyPrint.

Поток данных: анкета → `MenuRequest` → фильтрация → планировщик (beam search) → котировка покупок из снапшота цен → валидация → снапшот `MenuPlan` → web/PDF.

Ключевые принципы:

- **Контракты — источник истины.** Все документы (`MenuRequest`, `MenuPlan`, `Recipe`, `PriceSnapshot`…) в `app/services/contracts.py`. Базовый класс `Doc`: `extra="forbid"`, `schema_version`, количества — `Decimal` (сериализуются строками), timestamps — UTC-aware. Строки БД хранят версионированный JSON в колонке `document_json`; ORM-строки — только конверты.
- **Снапшоты.** `MenuPlan` встраивает `request_snapshot` и `recipe_snapshots`; отчёт рендерится только из снапшота, никогда не перечитывает каталог/цены.
- **Порты-протоколы.** `app/services/interfaces.py`: `RecipeParser`, `PriceSource`, `RecipeFilter`, `Quoter`, `MenuValidator`, `PdfRenderer`.
- **DI.** Сервисы получают `Session` в конструктор (`PlannerService(session)`); web — через FastAPI `Depends` + `app.state.session_factory`; CLI — через `ContextVar` (`app/commands/common.py::database_factory`). Планировщик собирается из чистых функций (`filtering`, `search`, `portions`, `validate`).
- **Каждый запрос — своя сессия:** `with session_scope(factory) as session:` (commit/rollback внутри). ORM-объекты между запросами не передаются.
- **Оптимистичная конкуренция:** проверка `_version(actual, expected)` → HTTP 409; `IntegrityError` тоже мапится в 409.
- **Деньги:** целые копейки в БД и контрактах; парсинг рублей только через `Decimal` (`money_kopecks()`), float запрещён. Неизвестные значения — `None`, никогда не 0 и не догадка.
- **Async только на краях:** web-хендлеры синхронные (SQLite); async — `PriceSource` (httpx), `WeeklyPriceUpdater` в `app/scheduler.py` (asyncio task, `Event`/`Lock`, восстановление прерванного обновления через `jobs_log`).
- **Безопасность** (`app/web/security.py`): `LocalOnlyMiddleware` (loopback, Origin/Sec-Fetch-Site), double-submit CSRF cookie `mp_csrf`, `TrustedHostMiddleware`, тело формы ≤ 2 MB.
- **Внешние сервисы:** Lenta MCP JSON-RPC (`app/services/prices/lenta_mcp.py`, httpx async); парсинг рецептов — `app/ingestion/fetch.py` (вежливый скрапер: rate-limit, resume через manifest, `SourceBlocked` на 403/429).

## Key Directories

| Путь | Назначение |
|---|---|
| `app/` | Весь рабочий код (пакет сборки hatchling) |
| `app/cli.py`, `app/commands/` | Typer CLI `mp`: `serve`, `doctor`, `backup`, `restore`, саб-аппы `recipes`, `plan`, `prices`, `ingest` |
| `app/main.py` | FastAPI app, lifespan, exception handlers |
| `app/config.py` | `Settings` (frozen dataclass) над `config.toml`; `setup_native_libs()` для Pango/fontconfig |
| `app/db/` | `models.py`, `session.py` (WAL/pragma, `session_scope`), `migrate.py` (авто-бэкап перед миграцией), `backup.py`, `maintenance.py` (`application_lock`), `migrations/` |
| `app/services/` | Доменные сервисы: `recipes/`, `planner/`, `prices/`, `profile/`, `shopping/`, `report/`; `contracts.py`, `interfaces.py` |
| `app/web/` | `routes/`, `templates/` (Jinja2), `forms.py`, `security.py` |
| `app/ingestion/` | Скрапер рецептов: `fetch.py`, `manifest.py`, `sources/`, `export.py` |
| `tests/` | pytest: `test_<module>.py` (~26 файлов), `conftest.py`, `factories.py`, `fixtures/` |
| `scripts/` | `setup_gtk.py` (Pango DLL для Windows), `seed_demo.py` (демо-каталог) |
| `requirements/` | Спецификации модулей `NN-*.md` — читать перед изменением соответствующего модуля |
| `data/seed/` | JSON-бандлы рецептов, `gtk-packages.json` (SHA-256 пины) |
| `src/mp/` | Пустой stub — не использовать, реальный пакет `app/` |

## Development Commands

Все команды через `uv` (PowerShell):

```powershell
uv python install 3.12
uv sync --frozen                  # установка зависимостей
uv run python scripts/setup_gtk.py  # Windows: Pango/GTK DLL для WeasyPrint
uv run mp doctor                  # проверка окружения
uv run mp serve                   # web на http://127.0.0.1:8000
uv run mp --help                  # CLI

uv run pytest -q                  # тесты
uv run ruff check app scripts tests
uv run mypy app
```

Три проверки (`pytest`, `ruff`, `mypy`) — обязательный gate перед завершением любой доработки. CI нет, проверки запускаются вручную.

Данные:

```powershell
uv run python scripts/seed_demo.py --database data/demo.db   # демо-каталог
uv run mp recipes import-bundle --file data/seed/household-rte-sample.json
uv run mp restore --file data/backups/mp-backup-….db         # сервер должен быть остановлен
```

## Code Conventions & Common Patterns

- `from __future__ import annotations` в каждом модуле; полная типизация (mypy strict не пройдёт иначе).
- Модульный docstring на русском со ссылкой на спеку: `"""PlannerService: оркестрация подбора меню поверх БД (07 §5)."""`
- Ruff: line-length 110, правила `E,F,W,I,UP,B,SIM,RUF`; `RUF001-003` игнорируются (кириллица — норма), `B008` — идиома Typer. Форматтера нет.
- SQLAlchemy: стиль `Mapped[...]`; приватные хелперы с `_`; логгер `log = get_logger(__name__)` в каждом модуле.
- Ошибки: доменные — `ValueError` (плохой ввод) / `LookupError` (не найдено); `app/main.py` мапит их в `error.html` (400/404/409, 409 — если сообщение содержит «конфликт»/«устаревш»). Адаптеры — свои исключения (`LentaMcpError`, `SourceBlocked`).
- Web: редирект после POST — 303 (`_redirect`); Jinja-фильтры `money`, `moscow_time`; неделя как `2026-W49`; `ZoneInfo("Europe/Moscow")` для отображения.
- Схемы: новые анкеты/меню пишутся как `schema_version=3`; версии 1/2 только читаются. Старые JSON-снапшоты не переписывать.
- Периоды меню: строго 7 или 31 день (21/93 слота).

## Important Files

- `pyproject.toml` — вся конфигурация: ruff, mypy (strict + pydantic plugin, exclude `app/db/migrations`), pytest (`asyncio_mode = "auto"`), entry point `mp = "app.cli:main"`.
- `config.toml` / `config-demo.toml` — конфиг приложения (TOML, не env); дефолты в `app/config.py:DEFAULTS`; переопределение файла — env `MP_CONFIG`. Неизвестные ключи TOML → `ValueError`.
- `alembic.ini` — `script_location = app/db/migrations`; URL подставляется из `app.config` в `env.py`.
- `app/services/contracts.py` — все Pydantic-контракты (~900 строк).
- `app/services/interfaces.py` — протоколы-порты.
- `app/db/maintenance.py` — `application_lock`: один сервер на БД; restore заблокирован при работающем сервере.
- `requirements/README.md` — индекс спецификаций.
- `docs/simplification-plan.md` — активный план рефактора (вынос цен из основного потока); содержит правила оркестрации изменений.

## Runtime/Tooling Preferences

- Python строго `>=3.12,<3.13` (`.python-version` = 3.12). Node/Bun не нужны.
- Пакетный менеджер — **uv** (`uv.lock`); не использовать pip/poetry. Установка — `uv sync --frozen`.
- Windows-first: WeasyPrint требует Pango DLL из `gtk/bin/` (ставит `scripts/setup_gtk.py`, пины SHA-256 в `data/seed/gtk-packages.json`). **Никогда не добавлять `gtk/bin` в PATH** — приложение само выставляет `WEASYPRINT_DLL_DIRECTORIES`/`FONTCONFIG_FILE`.
- Нет Docker, нет CI, нет JS-тулчейна. `deepseek_bash_*.sh` в корне — одноразовый скрипт, не часть приложения.

## Testing & QA

- pytest + pytest-asyncio (`asyncio_mode = "auto"` — `async def test_*` без маркеров). Покрытия и порогов нет.
- Тесты плоско в `tests/`, имя `test_<module>.py` зеркалит модуль `app/`; импорт фабрик: `from tests.factories import make_recipe`.
- `tests/conftest.py`: фикстуры на временной SQLite (`db_engine`/`session_factory`/`session`, `tmp_path`); autouse `forbid_live_http` запрещает живую сеть во всех тестах — только `httpx.MockTransport` / записанные артефакты (`data/source-checks/artifacts/`).
- Web-тесты: `fastapi.testclient.TestClient`. Фабрики `tests/factories.py`: деньги — `Decimal`/int копейки, замороженное `NOW`, TZ `Europe/Moscow`.
- Для UI-приёмки TestClient недостаточен — проверять в реальном браузере (`docs/simplification-plan.md`).
- Никогда не мигрировать реальные БД без бэкапа; для приёмки — временные БД + `MP_CONFIG`.

## Декомпозиция задач через субагентов

Нетривиальные задачи рекомендуется дробить на мелкие подзадачи и выполнять через субагентов. Задачи можно и нужно запускать параллельно, когда они независимы:

- Одна подзадача — один субагент. Независимые подзадачи — параллельно одним батчем; зависимые — последовательно.
- Каждому субагенту давать самодостаточное ТЗ: целевые файлы, что изменить, критерий приёмки. Субагент не видит контекст диалога.
- Каждому файлу — один владелец; два субагента не правят один файл одновременно.
- Результаты интегрировать и проверять централизованно: `uv run pytest -q`, `uv run ruff check app scripts tests`, `uv run mypy app` — после сборки.
- Мелкие правки (один файл, очевидное изменение) можно делать напрямую без субагентов.

## Git Workflow (обязательно)

Все доработки выполнять только в новых ветках, никогда напрямую в `main`:

```powershell
git checkout -b <feature-branch>
# ... изменения, проверки: uv run pytest -q; uv run ruff check app scripts tests; uv run mypy app
git push -u origin <feature-branch>
```

После завершения доработки: запушить ветку и создать pull request (`gh pr create`). **PR не мержить и не выполнять** — только отправить в git и оставить на ревью.
