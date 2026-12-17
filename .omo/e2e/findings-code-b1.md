# findings-code-b1 — три дефекта веб-слоя (анализ кода, read-only)

| # | Пункт | Корень (file:line) | Пользовательский эффект | Severity (оценка) |
|---|---|---|---|---|
| 1 | Внутренние подробности в ошибках | `app/main.py:104-108` (`str(exc)` в HTML); тексты `app/services/profile/service.py:136-139`, `app/services/planner/service.py:686-688`; BOM в `config.toml` — `app/config.py:65-75` | Сырой `str(exc)` в `error.html`; при конфликте версий видны номера ревизий; при BOM в конфиге — трейсбек `TOMLDecodeError` при старте, без дружелюбного сообщения | High |
| 2 | Кривой ключ недели | `app/web/routes/pages.py:93` → `app/web/templates/index.html:23` → `app/services/contracts.py:95-101` | `GET /?week=плохой-ключ` → 400 и английский текст «not enough values to unpack (expected 2, got 1)» вместо подсказки о формате | High |
| 3 | «Принятое меню» без плана | `app/web/templates/index.html:56`; контекст `app/web/routes/pages.py:181-184`, fallback `app/web/routes/pages.py:472-482` | Ссылка «Принятое меню» рендерится всегда; на неделе без плана — 303-редирект на `/survey?week=…` без объяснения | Medium |

---

## 1. Внутренние подробности в пользовательских ошибках

- Механизм: в `app/main.py` пять обработчиков:
  `StarletteHTTPException` → `exc.status_code`, текст подменяется только для `Not Found` / `Method Not Allowed` (`app/main.py:77-86`);
  `RequestValidationError` → 422, дружелюбное сообщение + `validation_issues` из `exc.errors()` (`:89-101`);
  `ValueError` → 409 если в `str(exc).casefold()` есть «конфликт»/«устаревш», иначе 400 (`:104-108`);
  `LookupError` → 404 (`:111-113`);
  `IntegrityError` → 409 с фиксированным русским текстом (`:116-123`).
  В HTML сырой текст попадает через `{{ message }}` в `app/web/templates/error.html:5` (и `validation_issues` в `:6`), причём `<p>{{ message }}</p>` — Jinja автоэкранирует, так что это не XSS, а именно утечка внутренних подробностей.
- Корень: `app/main.py:108` (`{"message": str(exc)}`), `app/main.py:113`, `app/web/templates/error.html:5-6`.
- Цитата кода:
  `status = 409 if any(word in str(exc).casefold() for word in ("конфликт", "устаревш")) else 400`
  `return templates.TemplateResponse(request, "error.html", {"message": str(exc)}, status_code=status)`
- (а) ValueError про конфликт версий: текст формируется в сервисах и содержит номера версий/ключ недели —
  `app/services/profile/service.py:136-139`: `f"конфликт версий анкеты {request.week_key}: ожидалась {expected_version}, в БД {row.version}"`;
  `app/services/planner/service.py:686-688`: то же с `row.week_key` / `expected` / `row.version`.
  Эти `ValueError` не перехватываются в роутерах, долетают до обработчика `ValueError` → HTTP 409, а весь текст с номерами ревизий выводится пользователю в `error.html:5`.
  Отдельно `app/web/routes/pages.py:109-111` даёт аккуратный текст «Конфликт версий: данные изменились. Обновите страницу.» — то есть в UI два разных уровня детализации для одной и той же ситуации.
- (б) BOM в `config.toml`: `app/config.py:65-75` делает `path.open("rb")` + `tomllib.load(f)` без `utf-8-sig` и без перехвата. BOM (байты EF BB BF) для `tomllib` — синтаксическая ошибка: `TOMLDecodeError: Invalid statement (at line 1, column 1)` (проверено на Python 3.12.13/3.13). `TOMLDecodeError` — подкласс `ValueError`, но возникает в `lifespan` (`app/main.py:32`) / в CLI `_bootstrap` (`app/cli.py:41`), то есть вне обработчиков приложения → сырой трейсбек, сервер не стартует; дружелюбного сообщения «config.toml содержит BOM/некорректный TOML» нет. Аналогично любой неизвестный/невалидный ключ (`:72-73`) валит старт с `ValueError` без указания файла. Если же конфиг испорчен уже после старта, `load_settings()` перечитывается на запросах `/pdf` и `/stores` (`app/web/routes/pages.py:558`, `:649`) — там `TOMLDecodeError` попадёт в обработчик `ValueError` и даст 400 с сырым английским текстом парсера.
- Пользовательский эффект: внезапные 400/409 с техническим текстом («конфликт версий анкеты 2026-W49: ожидалась 3, в БД 5»), а при BOM в конфиге — стектрейс вместо объяснения.
- Дефект / ожидаемое поведение: внутренние детали (номера версий, ключи, текст исключений парсера, `exc.errors()` с англоязычными сообщениями) не должны попадать в UI; ожидается единое дружелюбное сообщение + запись деталей в лог; для конфига — `utf-8-sig` и понятная ошибка с путём к файлу.
- Предложение (1–2 строки): в обработчиках `ValueError`/`LookupError` показывать фиксированный текст по типу ошибки, а `str(exc)` писать только в лог; в `load_settings` читать с `encoding`/`utf-8-sig` (или явно отбрасывать BOM) и оборачивать `TOMLDecodeError` в `ValueError(f"config.toml: {path}: …")`.

---

## 2. Кривой ключ недели (`GET /?week=плохой-ключ`)

- Механизм: `/` принимает `week: str | None` без валидации (`app/web/routes/pages.py:171-172`), в context кладётся как есть (`:177`); в шаблоне он передаётся в глобальную функцию `menu_period` = `MenuPeriod.from_key` (`app/web/routes/pages.py:93`; вызов `app/web/templates/index.html:23`). `MenuPeriod.from_key` (`app/services/contracts.py:95-101`) не проверяет формат за пределами regex `\d{4}-W\d{2}`: для `плохой-ключ` regex не совпадает → идёт ветка `key.rsplit("-P", 1)` → распаковка в две переменные → `ValueError: not enough values to unpack (expected 2, got 1)`.
- Проверено фактически (без запуска сервера, прямой вызов): `MenuPeriod.from_key('bad-key')` → `ValueError: not enough values to unpack (expected 2, got 1)`; `'2026-W99'` → `ValueError: Invalid week: 99` (`date.fromisocalendar`); `'abc-P7'` → `pydantic_core.ValidationError` с англоязычным описанием и ссылкой `https://errors.pydantic.dev/...`; `'2026-13-01-P9'` → `ValidationError` из 2 ошибок.
- Статус/что видит пользователь: исключение возникает при рендере ответа внутри хендлера (`TemplateResponse` рендерит синхронно, `starlette/templating.py:43`), его ловит обработчик `ValueError` (`app/main.py:104-108`) — `ValidationError` в Pydantic v2 наследует `ValueError`, поэтому тоже попадает туда. Итог: HTTP **400** и `error.html` с заголовком «Не удалось выполнить действие» и **сырым** текстом исключения в `<p>{{ message }}</p>` (`app/web/templates/error.html:3,5`) — т.е. по-английски, например «not enough values to unpack (expected 2, got 1)» или текст pydantic-ошибки. Не 500 и не редирект; `error.html` используется, но с техническим текстом.
- Корень: `app/services/contracts.py:96-101` (парсер не валидирует ключ и бросает необработанное `ValueError`); точка входа без валидации — `app/web/routes/pages.py:171-172`; глобал шаблона — `app/web/routes/pages.py:93`.
- Цитата кода:
  ```python
  if re.fullmatch(r"\d{4}-W\d{2}", key):
      ...
  start, duration = key.rsplit("-P", 1)
  ```
- Пользовательский эффект: ввод/клик по ссылке с испорченным `week` даёт страницу ошибки с английским сообщением интерпретатора и без подсказки, что ключ должен быть `YYYY-Www` или `YYYY-MM-DD-P7/P31`. Дополнительно: `/plan?week=<плохой>` редиректит на `/?week=<плохой>` (`pages.py:472-475` → `_week_start` `:122-126`), после чего пользователь упирается в тот же 400.
- Дефект / ожидаемое поведение: `MenuPeriod.from_key` должен бросать доменный `ValueError` на русском с описанием допустимых форматов (или `LookupError`), а роутер — валидировать `week` (`Query(pattern=...)`) и отдавать 400/404 с дружелюбным текстом/редиректом на текущую неделю.
- Предложение (1–2 строки): добавить в `MenuPeriod.from_key` явную проверку двух форматов и `raise ValueError("Ключ недели должен быть вида 2026-W49 или 2026-01-05-P7")`; в `index` (`pages.py:171`) валидировать `week` до рендера и при ошибке подставлять `_week()` с сообщением-плашкой.

---

## 3. «Принятое меню» в истории недель без принятого меню

- Механизм: блок «Ваши сохранённые периоды» перебирает `weeks`, а это выборка только по `WeekRequestRow` (анкеты), без join/фильтра по `PlanRow` и без `state`: `select(WeekRequestRow.week_key, WeekRequestRow.version)` (`app/web/routes/pages.py:181-184`). В шаблоне для каждой записи безусловно рендерится `<a href="/plan?week={{ record.week_key }}">Принятое меню</a>` (`app/web/templates/index.html:56`) — признака «есть ли активный план» в контексте нет.
- Корень: `app/web/templates/index.html:56`; источник контекста — `app/web/routes/pages.py:181-184`.
- Цитата кода:
  ```jinja
  {% for record in weeks %}...<a href="/survey?week={{ record.week_key }}">Анкета</a> · <a href="/plan?week={{ record.week_key }}">Принятое меню</a>
  ```
- Куда ведёт переход: `/plan?week=<key>` → `plan_view` (`pages.py:485-492`) → `_plan_page_context` (`:457-482`). При отсутствии активного плана: если анкета недели есть — ищется draft текущей версии (`:477-479`), при наличии → `303 /preview?id=…`, иначе → `303 /survey?week=<key>` (`:482`); если анкеты нет вовсе → `_week_start` (`:472-475`) → `303 /setup` (нет профиля) или `303 /?week=<key>#new-calculation` (`:122-126`). Ветка `raise HTTPException(404, "Нет принятого меню")` (`:429-430`) в этом пути недостижима, потому что `_plan_page_context` не вызывает `_plan_context` без активного плана.
- Пользовательский эффект: на неделе, где меню не принято (только анкета или вообще ничего), ссылка «Принятое меню» всё равно отображается и молча уводит на анкету или на главную с якорем `#new-calculation` — без объяснения, что принятого меню нет; выглядит как «кликнул, а меню пропало». При этом блок «Сохранённые меню и черновики» ниже (`index.html:58`) корректно помечает записи «Черновик»/«Принятое меню» по `record.state`.
- Дефект / ожидаемое поведение: подпись/наличие ссылки должны зависеть от факта активного плана (например, `has_plan`/`state` в выборке `weeks`), а при отсутствии — либо не рендерить «Принятое меню», либо вести на анкету/черновик с явной подписью и подсказкой «меню ещё не принято».
- Предложение (1–2 строки): расширить выборку `weeks` до `outerjoin(PlanRow)` с `PlanRow.is_active == 1` и передавать в шаблон `plan_id`/`state`; в `index.html:56` рендерить «Принятое меню» только при активном плане, иначе «Анкета»/«Черновик».



