# Браузерные e2e-тесты

Настоящий Chromium ходит только на `http://127.0.0.1:<port>`; приложение поднимается
отдельным процессом `uvicorn`, база и каталог временные. `TestClient` не используется.
Обычный `pytest` эти тесты не запускает: маркер `e2e` исключён через
`addopts = "-m 'not e2e'"`.

## Зависимости и браузер

```powershell
uv sync --frozen --group e2e
uv run playwright install chromium
```

На Linux для PDF нужны системные Pango/HarfBuzz: `playwright install --with-deps chromium`
не ставит их; в CI они устанавливаются отдельным шагом.

## Запуск

```powershell
uv run pytest -m e2e tests/e2e `
  -o addopts="" `
  --browser chromium `
  --screenshot=only-on-failure `
  --full-page-screenshot `
  --tracing=retain-on-failure `
  --output=test-results `
  --html=reports/e2e/report.html
```

Windows-обёртка делает то же самое:

```powershell
scripts/e2e_visual.ps1
```

Один сервер на всю сессию, `xdist` не используется (общая SQLite). Порт берётся
через `bind(("127.0.0.1", 0))`, конфиг — временный TOML со всеми абсолютными путями,
передаётся через `MP_CONFIG`. Готовность — `urllib.request` на `/health`,
не `httpx` (в тестах живой HTTP через httpx запрещён).

Для 7 дней и одного перекуса сценарий ждёт 28 слотов; перекусы включаются в
расширенном режиме `/start?mode=advanced`. Бюджет генерации — 240 с,
таймаут навигации и действий Playwright — 300 000 мс.

## Артефакты

- `reports/e2e/report.html` — HTML-отчёт; каждый шаг содержит full-page PNG.
- `reports/e2e/screenshots/` — те же PNG отдельными файлами.
- `reports/e2e/server.log` — stdout/stderr uvicorn.
- `reports/e2e/downloads/` — PDF меню и списка покупок, проверенные через pymupdf.
- `test-results/` — скриншот и trace упавшего теста при `--screenshot=only-on-failure`
  и `--tracing=retain-on-failure`.

Открыть отчёт локально:

```powershell
start reports/e2e/report.html
```

В CI job `e2e` загружает `reports/e2e/` и `test-results/` как артефакт `e2e-report`.

## Что проверяют сценарии

- `test_quick_flow.py`: `/start?mode=advanced` с двумя участниками и одним перекусом →
  7 дней × (3 основных + 1 перекус) = 28 слотов, `data-day`/`data-meal`/`data-meal-index`,
  подпись «Перекус 1»; `/shopping` (галочка → reload → `.shopping-item.is-bought`);
  `/plan`; `/pdf` и `/shopping/pdf` (сигнатура `%PDF`, текст меню содержит
  «Перекус»); `/feedback?meal=obed` (лайк → reload → счётчик); 404.
- `test_visual_pages.py`: скриншоты и базовые проверки простого `/start` (только
  участники и длительность, активная вкладка «Простой», нет `snacks_per_day`),
  `/start?mode=advanced` (пресеты, исключения, аллергены, приёмы пищи/перекусы,
  бюджет, предпочтения, два дня и селект перекусов), `/setup`, `/survey?week=…`,
  `/catalog`, `/feedback?meal=any`.
- `test_feedback_scoped.py`: независимые оценки `obed` и `uzhin`, разные рецепты,
  отдельные счётчики и подписи выбранного приёма.

## Селекторы для логики

Текст интерфейса — для проверки подписей, не для ветвлений. Стабильные крючки:

- слот меню: `article.meal-slot`, `data-day`, `data-meal`, `data-meal-index`;
- число слотов: `[data-slot-count]` (значение связано с `slots_per_day`);
- старт: переключатель `nav.slot-switch a[href="/start?mode=simple"]` /
  `a[href="/start?mode=advanced"]` (`aria-current="page"`), `input[name=duration_days]`;
  в расширенном режиме — `input[name=add_snacks]`, `select[name=snacks_per_day]`;
- покупки: `form[action=/shopping/check]`, `input[name=bought]`;
- обратная связь: `form[action=/feedback/vote]`, `input[name=meal_slot]`,
  `input[name=verdict]`.

PDF проверяется по тексту и числу страниц, а не по пикселям; скриншоты не
сравниваются между ОС и версиями браузера — только фиксируются как артефакт.

## Ограничения

- 31 день не запускается в PR: это долгий сценарий для ручного прогона.
- Пароли/внешняя сеть не нужны; сервер доступен только с loopback.
- PDF требует Pango/GTK. На Windows при отсутствии библиотек:
  `uv run python scripts/setup_gtk.py` и `uv run mp doctor`.
- Один процесс сервера на сессию; тесты не изолированы по БД между собой
  (сценарии не должны зависеть от порядка, кроме общего временного каталога).
