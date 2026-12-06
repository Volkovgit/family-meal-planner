# План упрощения приложения

1. **Разделить модули.** Сбор и каталог рецептов независимо от настроек семьи, генерации меню и расчёта цен.

2. **Упростить базу рецептов.** Название, описание, текстовые шаги, ингредиенты с количеством и единицами. Выход порций и калорийность — для расчёта питания; время приготовления — необязательно.

3. **Семья — только в настройках.** Состав семьи и дневные калории каждого сохраняются, автоматически используются при генерации. Там же добавить адрес для будущего поиска цен.

4. **Упростить создание меню:**
   - первый экран — исключить продукты;
   - второй — необязательно выбрать желательные продукты;
   - третий — выбрать период и сформировать меню;
   - результат — просмотр меню и замена блюд.

   Текущий удобный выбор продуктов сохранить. Повторный ввод данных семьи убрать.

5. **Добавить периоды: неделя и месяц.** Соответственно 7 и ровно 31 последовательный календарный день. Генерация, сохранение, просмотр и список продуктов учитывают выбранный период.

6. **Отключить цены.** Расчёт стоимости оставить отдельным неиспользуемым модулем. Убрать из основного сценария ввод цен, бюджет, выбор магазина и зависимость генерации от наличия цен.

7. **Перенести данные и проверить сценарии.** Сохранить существующие рецепты, настройки и историю. Проверить повторную генерацию без ввода семьи, пропуск желательных продуктов, меню на 7/31 день и работу без цен.

## Фактическое состояние и границы работы

Состояние ниже установлено чтением текущих исходников и существующих assertions, без запуска приложения, pytest, Ruff или mypy. Прежние успешные проверки не доказывают готовность текущего дерева после частичного изменения ценового сценария.

| Область | Что уже есть | Что осталось |
|---|---|---|
| Safety: восемь MAJOR из исходного ревью | Снимки исключений, защита ревизий, пересчёт единиц, неоднозначные алиасы, неизменяемая идентичность источника, очистка скрытых пожеланий, общая блокировка CLI/restore, история повторов с обеих сторон периода | Сохранить механизмы; выполнить свежие перечисленные ниже регрессии |
| Шаг 1: границы модулей | Независимый каталог; `ShoppingList` без стоимости; чтение прежних котировок | Завершить частичный переход основного планировщика на сценарий без цен |
| Шаг 2: карточка рецепта | Описание, шаги, ингредиенты, выход и калории; простая форма; чтение старых дополнительных сведений | Повторная ограниченная приёмка, не новая реализация |
| Шаг 3: семья | `ProfileService.with_current_profile()` и `PlannerService.generate_for_week()` применяют актуальные настройки; принятые снимки не переписываются | Исправить устаревшую магазинную предпосылку retry-регрессии |
| Шаг 4: пользовательский процесс | Три экрана, необязательные желательные продукты, групповой выбор, отдельный предпросмотр замены | Свежие настоящие браузерные клики после завершения шага 6 |
| Шаг 5: периоды | `MenuPeriod`, 7/31 день, 21/93 слота во всех основных слоях; миграция старых ISO-недель и тест настоящего restore | Точечный устаревший тест запрещает версию 3; свежая приёмка после шага 6 |
| Шаг 6: цены | Есть частичные изменения сервиса, CLI, форм и навигации, новый `CostService` | **Не завершён и не проверен**: согласовать оставшиеся callers и assertions, доказать оба сценария |
| Шаг 7: перенос и приёмка | Часть механизмов и тестов уже появилась в шаге 5 | Как отдельный завершающий этап не выполнен: миграция/restore, регрессии, браузер, согласованная документация |

### Точное состояние прерванного шага 6

- `app/services/planner/service.py`: `PlannerService._pricing_enabled = False`; `generate_for_week()` не строит ценовой снимок даже для старой бюджетной анкеты. `_evaluate()` убирает цену/котировку только из копии новой ревизии. `get_document()` продолжает читать прежний JSON без записи.
- `app/services/prices/planning.py`: добавлен `CostService(PlannerService)` с `_pricing_enabled = True` и явным `reprice()`. `app/services/planner/reprice.py` сохраняет проверку магазина, даты, карты и исходной ревизии.
- `app/commands/plan.py`: у `profile week` уже нет бюджета, у `plan` нет команды переоценки; `plan_show()` показывает количества. В `app/commands/prices.py` уже зарегистрирован `mp prices reprice`.
- `app/web/forms.py::week_from_form()` очищает бюджет и локальный магазин вместе со старыми скрытыми пожеланиями. `app/web/templates/base.html` больше не ведёт к ценам/магазинам; `profile_fields.html` оставляет только необязательный адрес для будущего поиска.
- `app/web/templates/plan.html`, `shopping.html`, `generate_result.html` и `app/services/report/renderer.py::_report()` имеют отдельные ветки для количества без цены и настоящей архивной котировки. Их не надо заменять одинаковым пустым или нулевым ценовым отчётом.
- Осталась несогласованная веб-цепочка: `app/web/routes/revisions.py::reprice_menu()` сохраняет ценовой preview через `CostService`, но обычные `pages.py::preview/accept/confirm_home` используют `PlannerService`, который при повторной оценке снимает котировку. Основному веб-процессу переоценка больше не нужна; явный модуль стоимости должен иметь собственный согласованный путь сохранения/принятия через CLI.
- `tests/test_plan_history.py::planner_case`, `tests/test_reprice.py::reprice_case` и часть callers уже переключены на `CostService`. Это частичный переход, не доказательство завершения.
- Статически устарели: `tests/test_web.py::test_real_generation_persisted_preview_accept_shopping_and_pdf` требует `7000.01`, `399.96`, ценовую корзину и форму `/reprice`, которой уже нет; `test_direct_generation_retry_uses_refreshed_version_when_profile_is_incomplete` считает отсутствие магазина ошибкой. `tests/test_report.py::test_draft_without_quote_preserves_unknown_totals` требует ценовые строки для документа без котировки.
- Отдельный хвост шага 5: `tests/test_service_boundaries.py::test_menu_contract_rejects_unsupported_and_coerced_versions` всё ещё включает `3` в неподдерживаемые версии, хотя `VersionedPeriodDoc` законно принимает 1/2/3.

## Обязательные инварианты

1. Каталог и импорт рецептов независимы от семьи, меню, цен и запущенного веб-сервера. Не вводить вторую модель рецепта.
2. Минимальная пригодная карточка: название, описание, шаги, ингредиенты с количеством/единицей, выход порций, положительная калорийность готовой порции. Неизвестные масса/БЖУ остаются неизвестными; известные дополнительные сведения и ручные поправки сохраняются. Время приготовления необязательно и не ограничивает подбор.
3. Новый расчёт всегда берёт актуальных участников, калории, ограничения, инструменты и повторы из настроек, даже при существующей анкете. Профильные и периодные исключения различаются; пустой выбор периода не снимает постоянный запрет. Старые принятые снимки остаются прежними.
4. Основной процесс: исключения, необязательные желательные продукты, период/генерация, просмотр/замена. «Пропустить» очищает желательные; старые текстовые/скрытые условия не возвращаются. Желательные мягкие, строгие исключения важнее.
5. Период определяется только `start_date` и `duration_days`: ровно 7 либо 31 последовательный календарный день. `week_key` только производный ключ. Три приёма в день: 21/93 уникальных слота, индексы 0–6/0–30. Нельзя обрезать месяц до календарной границы, февраля или четырёх недель.
6. Генерация, валидация, сохранение, чтение, замена последнего дня, список продуктов, CLI, веб и PDF используют один период. Калории каждого участника каждого дня остаются в пределах ±5%; строгие ограничения и окно повторов не ослабляются.
7. Новые анкеты/черновики/меню записываются с `schema_version=3`; читаются версии 1/2/3. Рецепты остаются версии 2 с чтением версии 1. Старые ISO-недели начинаются с прежнего понедельника, включая `2020-W01` с 30.12.2019.
8. Основное меню работает без магазина, бюджета, товаров, наблюдений цен и котировки. Отсутствие цены не заменять фиктивным магазином, бюджетом, корзиной или нулевой стоимостью. `price_snapshot` и `quote`/`basket_quote` отсутствуют по смыслу, а не содержат подставные значения.
9. Рабочий расчёт стоимости сохраняется отдельным явно вызываемым модулем. Настоящие архивные котировки, состав товаров, происхождение цен, бюджет и копейки продолжают читаться из сохранённой истории. Отключение новых цен не означает удаление старых полей или таблиц.
10. Домашние продукты сохраняют вклад в ингредиенты и калории; принятие требует подтверждения итогового объёма. Рост потребности при замене требует нового подтверждения. Галочки покупок отдельны; меняющаяся позиция сбрасывает галочку.
11. Принятое меню не меняется до принятия проверенной новой ревизии. Архивная замена/переоценка не отменяет новые блюда. Старый JSON не переписывается ради просмотра или новой версии контракта.
12. Перед миграцией существующей БД нужен согласованный backup через SQLite Online Backup API. Restore и миграции эксклюзивны; CLI держит shared-lock до закрытия соединений и выхода команды. Не копировать работающий `.db` отдельно от WAL.

## Правила следующему оркестратору

- Реализацию выполнять **только новыми субагентами, строго последовательно**, по заданиям A–G ниже. Новый субагент на каждое задание; следующая задача не начинается до завершения предыдущей и зелёных проверок после её последних изменений.
- В начале A сопоставить приведённую инвентаризацию с текущими файлами. Если пользователь успел изменить код, сохранить его изменения и уточнить только затронутую задачу. Не начинать шаг 6 заново и не удалять его частичную реализацию.
- Каждый исполнитель читает этот план, `pyproject.toml` и релевантные skills; меняет только свою область и непосредственно затронутые callers/assertions. Изменяемые экспортируемые символы сначала проверить через LSP references, если подходящий сервер доступен. Текущий Ruff LSP не поддерживает references; не выдавать его за такую проверку.
- Сначала все изменения задачи, затем её фокусированные тесты и scoped Ruff/mypy. Не запускать всю suite, весь `tests/test_planner.py` или общий mypy ради узкой задачи. Не менять приложение обратно под устаревшие assertions. Новые тесты добавлять для перечисленных потребительских edge cases, не для wiring.
- Оркестратору передавать только факт выполнения и точные команды/результаты проверок; при блокере — конкретную причину. Старый handoff не заменяет свежие проверки. Не начинать следующую задачу с красными проверками предыдущей.
- Реальные БД не переписывать и не мигрировать без backup. Для приёмки использовать временные базы/копии и отдельные абсолютные пути конфигурации. Не коммитить, не откатывать чужое, не оставлять одноразовые скрипты в репозитории.
- Команды ниже предназначены **для будущей реализации**, а не являются отчётом об уже выполненных проверках.

## Последовательные задания

### A. Точечная корректировка контракта версии из шага 5

**Область:** только `tests/test_service_boundaries.py::test_menu_contract_rejects_unsupported_and_coerced_versions`.

1. Удалить `3` из набора версий, которые должны отклоняться. Сохранить отказы для неподдерживаемых и coerced значений, включая строки, bool и float.
2. Не менять `VersionedPeriodDoc`, не возвращать новые документы к версии 2. Существующие проверки новой ревизии старого меню уже доказывают запись версии 3.

**Проверки после изменения:**

```powershell
uv run pytest -q tests/test_service_boundaries.py::test_menu_contract_rejects_unsupported_and_coerced_versions tests/test_periods.py::test_legacy_accepted_snapshot_can_create_version_three_revision
uv run ruff check tests/test_service_boundaries.py
```

**Готово:** обе старые версии дают новую ревизию 3 без изменения исходного JSON; отрицательные проверки версии зелёные. Production-код здесь не меняется, mypy не нужен.

### B. Завершить шаг 6 в ядре и отдельном ценовом CLI

**Область:** `app/services/planner/service.py`, `app/services/prices/planning.py`, `app/services/planner/reprice.py`, `app/commands/plan.py`, `app/commands/prices.py`; при необходимости только непосредственно затронутые ветки `app/services/planner/search.py` и `validate.py`. Тесты: `tests/test_service_boundaries.py`, `tests/test_plan_history.py`, `tests/test_reprice.py`, `tests/test_cli.py`.

1. Сохранить основной вход `PlannerService` без цен. Генерация из старой анкеты с настоящим бюджетом/магазином также не должна обращаться к `PricesService.build_snapshot()` или `shopping.quote()`. Не очищать архивные документы и не подставлять новые ценовые значения.
2. Расширить существующий `test_unpriced_menu_persists_replaces_and_exports_without_price_data`: проверить отсутствие/наличие старого положительного бюджета и настоящего сохранённого магазина независимо друг от друга. Для случая без магазина/цен таблицы должны оставаться пустыми. Проверить generate, save_draft, reload/get_result, save_plan, replace, повторное принятие, shopping checks и неизменность старого JSON.
3. В каждой новой основной ревизии должны отсутствовать ценовые снимки/котировки и попытка бюджетного поиска; `ShoppingList` содержит реальные количества всех блюд. Не удалять проверки количества, домашних подтверждений, калорий, исключений, ревизий и повторов.
4. `CostService` оставить единственным явным сервисным входом в сохранённую ценовую ветку. В явном расчёте стоимости требовать настоящий бюджет и магазин; отсутствие предпосылок не должно молча превращать ценовой запрос в успешное меню без цены. Переоценка сохраняет блюда, порции, снимки рецептов и домашние ответы; меняются только новая котировка/ревизия.
5. Проверить `app/commands/prices.py::reprice`: неготовый результат сохраняется только как preview, `--accept` принимает только ready; отсутствующие цены/неполные данные не меняют активное меню. Оставить `mp prices reprice`; не возвращать `mp plan reprice` или бюджет в обычный `profile week`.
6. Завершить переключение ценовых fixtures/callers в `tests/test_plan_history.py` и `tests/test_reprice.py` на `CostService` там, где действительно проверяется стоимость. Для обычных меню сохранить `PlannerService`; не переключать все тесты на ценовой сервис, чтобы скрыть ошибки отключения.
7. Добавить потребительскую CLI-регрессию в существующий `tests/test_cli.py` для нового явного `prices reprice`: preview, принятие, неизменность предыдущей ревизии, отказ без бюджета/магазина. Сохранить реальные копейки и проверки missing/stale/over_limit.

**Проверки ядра и CLI:**

```powershell
uv run pytest -q tests/test_service_boundaries.py tests/test_plan_history.py
uv run pytest -q tests/test_reprice.py -k "not test_web_reprice_persists_preview_and_checks_csrf_version"
uv run pytest -q tests/test_cli.py
uv run ruff check app/services/planner/service.py app/services/prices/planning.py app/services/planner/reprice.py app/services/planner/search.py app/services/planner/validate.py app/commands/plan.py app/commands/prices.py tests/test_service_boundaries.py tests/test_plan_history.py tests/test_reprice.py tests/test_cli.py
uv run mypy app/services/planner/service.py app/services/prices/planning.py app/services/planner/reprice.py app/services/planner/search.py app/services/planner/validate.py app/commands/plan.py app/commands/prices.py
```

Единственный временно исключённый здесь веб-узел перенести в задание C; это не итоговое исключение из приёмки.

**Готово:** оба сервисных сценария и их CLI согласованы; новая чистая БД генерирует/принимает/заменяет меню без магазина/цен, а явный ценовой путь работает на настоящих данных. Архив читается без записи.

### C. Завершить шаг 6 в вебе/PDF и обновить затронутые assertions

**Область:** `app/main.py`, `app/web/routes/pages.py`, `app/web/routes/revisions.py`, `app/web/forms.py`, `app/web/templates/base.html`, `profile_fields.html`, `survey.html`, `plan.html`, `shopping.html`, `generate_result.html`, `app/services/report/renderer.py`; тесты `tests/test_web.py`, `tests/test_reprice.py`, `tests/test_report.py`.

1. Завершить чистый переход: убрать устаревший веб-вход `/reprice` и его подключение `revisions_router` из `app/main.py`. Рабочий код стоимости, `CostService`, `app/services/planner/reprice.py`, `mp prices reprice`, `mp prices ...` и `mp stores ...` сохранить. Не создавать ценовой preview, который обычный `/preview` или `/accept` незаметно лишает котировки.
2. Перенести смысл `test_web_reprice_persists_preview_and_checks_csrf_version` в явный CLI-тест из B: отдельный preview, проверка версии, сохранность активной ревизии. Удалить только устаревшее требование существования обычного веб-пути переоценки; CSRF и optimistic-lock остальных POST оставить покрытыми существующими веб-тестами. После удаления не оставлять неиспользуемые импорты/пустой модуль.
3. В `test_real_generation_persisted_preview_accept_shopping_and_pdf` удалить требования `7000.01`, `399.96`, МСК-снимка цен и формы `/reprice`. Вместо них проверить реальные количества из сохранённого `ShoppingList`, отсутствие котировки/ценовых контролов, прежние шаги/источники, сохранение галочек и настоящий PDF. Не удалять весь сквозной тест.
4. В `test_direct_generation_retry_uses_refreshed_version_when_profile_is_incomplete` заменить снятие магазина настоящей неполнотой профиля: сохранить профиль с `restrictions_answered=False`. Проверить причину о неотвеченных ограничениях, обновлённую version=2, повторную форму без ложного 409 и отсутствие сохранённого плана. Не возвращать обязательный магазин.
5. В `test_draft_without_quote_preserves_unknown_totals` убрать требования неизвестных бюджетных сумм: без котировки ценовых строк вообще нет. Сохранить проверку неизвестных порций/калорий черновика. Для настоящей архивной котировки оставить `test_render_draft_pdf_marks_unknown`, `test_report_preserves_quote_totals_and_exact_observation_reference`, `test_reserve_and_validation_not_invented`, `test_report_ignores_live_data`: неизвестная цена не превращается в ноль, настоящая сумма не исчезает.
6. Проверить обычную и admin-навигацию, настройки семьи, три шага, preview, принятие, замену, список и PDF: нет обязательного ввода цен/бюджета/магазина. Прямые отдельные страницы инструментов стоимости можно сохранить вне основного процесса. Адрес остаётся необязательным и не запускает сеть при сохранении.
7. Архивные `/plan`, `/shopping` и PDF по ID читают сохранённые настоящие котировки без обновления и записи старого JSON. Новые меню показывают количества, без `0.00 ₽`, выдуманных SKU/фасовок и «неизвестного бюджета».

**Проверки после полного изменения callers:**

```powershell
uv run pytest -q tests/test_web.py::test_real_generation_persisted_preview_accept_shopping_and_pdf tests/test_web.py::test_survey_generation_without_store_or_prices tests/test_web.py::test_unpriced_plan_shopping_and_pdf_without_store tests/test_web.py::test_direct_generation_retry_uses_refreshed_version_when_profile_is_incomplete tests/test_web.py::test_settings_change_refreshes_existing_survey_and_preserves_accepted_snapshot tests/test_web.py::test_local_host_origin_csrf_and_offline_assets
uv run pytest -q tests/test_report.py tests/test_reprice.py tests/test_cli.py
uv run ruff check app/main.py app/web/routes app/web/forms.py app/services/report/renderer.py tests/test_web.py tests/test_report.py tests/test_reprice.py tests/test_cli.py
uv run mypy app/main.py app/web/routes app/web/forms.py app/services/report/renderer.py
```

**Готово:** шаг 6 завершён только после зелёных B и C. Нет обычного веб-входа переоценки; отдельная стоимость и архивная история сохранены. TestClient здесь не считается браузерной приёмкой.

### D. Шаг 7: миграция и настоящий restore на копии

**Область:** `app/db/migrations/versions/71d3b6a849c2_explicit_menu_periods.py`, `app/db/migrations/env.py`, `app/db/migrate.py`, `app/db/backup.py`, `app/db/maintenance.py`, `app/commands/common.py`; существующие `tests/test_migrations.py`, `tests/test_backup.py`, `tests/test_maintenance_cli.py`.

1. Не писать новую миграцию только потому, что шаг 7 ещё не закрыт. Уже существующая `71d3b6a849c2` после `4ce821fa9b71` добавляет явный период и версию 3 в анкеты, не трогая JSON планов, ключи и optimistic versions. `downgrade()` требует restore, не обрезает месяцы.
2. Расширить `test_period_migration_backs_up_restores_and_reads_legacy_accepted_menu` для версии 1 и 2: исходная база содержит рецепты с ручными/дополнительными полями, профиль, анкету, accepted/superseded/draft историю, галочки, настоящие store/mapping/price records. Сравнить значения и идентичности после переноса; строки вне разрешённого изменения анкеты не должны теряться.
3. Перед upgrade зафиксировать ожидаемые данные и ревизию Alembic. Проверить, что backup содержит именно предмиграционные документы. Для `2020-W01` после upgrade начало 30.12.2019, конец 05.01.2020, длительность 7; новый формат анкеты не сбрасывает пользовательскую version.
4. Выполнить реальный `restore_db()` из полученного backup в отдельную временную базу, не поверх пользовательской. Проверить `PRAGMA integrity_check`, прежнюю Alembic revision и восстановленные рецепты, настройки, анкеты, всю историю/котировки, галочки и цены. Существующий тест уже делает restore и сравнивает основные JSON; дополнить недостающие данные, не заменять restore чтением файла backup.
5. Прочитать старое принятое меню сервисом, открыть его веб-представление и отрендерить PDF на копии. Проверить прежние даты, настоящую котировку и неизменность исходного snapshot JSON. Повторный upgrade head не создаёт лишний backup и не переписывает данные.
6. Сохранить эксклюзивность restore/online Alembic и shared-lock CLI на весь срок жизни сессий, включая время после commit. Существующие межпроцессные тесты должны доказать отсутствие записи в окно между страховочной копией и заменой БД.

**Проверки только на временных базах:**

```powershell
uv run pytest -q tests/test_migrations.py tests/test_backup.py tests/test_maintenance_cli.py
uv run ruff check app/db/migrations/versions/71d3b6a849c2_explicit_menu_periods.py app/db/migrations/env.py app/db/migrate.py app/db/backup.py app/db/maintenance.py app/commands/common.py tests/test_migrations.py tests/test_backup.py tests/test_maintenance_cli.py
uv run mypy app/db/migrate.py app/db/backup.py app/db/maintenance.py app/commands/common.py
```

Миграции исключены из mypy настройкой проекта; не выдумывать отдельный режим их проверки.

**Готово:** подтверждены backup до изменения, настоящее восстановление с проверкой данных на копии, чтение старой истории и отсутствие потерь. Production-БД для приёмки не изменялась.

### E. Шаг 7: периоды, актуальная семья и все регрессии исходного ревью

**Область:** соответствующие существующие тесты ниже; production-корректировки только при реально выявленном отказе, в его непосредственном владельце. Не переписывать уже реализованные этапы 1–5.

1. Проверить полный цикл 7/31 дня на маленьком детерминированном каталоге: generate, preview/reload, accept, last-day replacement, список и PDF, CLI и веб. Ровно 21/93 уникальных слота; остальные 20/92 не меняются при замене. Индексы 7 для недели и 31 для месяца отклоняются.
2. Выполнить все календарные параметры `test_exact_calendar_period_preserves_start_and_crosses_boundaries`: 29.01.2026–04.02.2026; 29.12.2026–04.01.2027; 01.02.2026–03.03.2026; 01.02.2028–02.03.2028; 15.04.2026–15.05.2026; 29.12.2026–28.01.2027. Длины 28/29/30 и прочие неподдерживаемые значения не становятся «месяцем».
3. Проверить новый расчёт существующей анкеты после изменения участников, калорий и строгих ограничений. Проверять каждого участника каждый день, не среднее семьи; старый accepted JSON неизменен. Семейные поля, подложенные формой периода, не должны переопределять профиль.
4. Для MAJOR-исправлений сохранить и выполнить конкретные регрессии из таблицы. Они уже есть; не создавать вместо них похожие тесты с выдуманными именами.

| Исходный дефект | Действующий механизм | Существующие pytest node IDs |
|---|---|---|
| Теряются названия/алиасы строгих исключений при замене/переоценке | `excluded_ingredients`, `_excluded_ingredients()`, `PlannerService._evaluate()`, `shopping.quote` проверяет состав | `tests/test_plan_history.py::test_product_composition_exclusion_survives_saved_revision`, `tests/test_shopping.py::test_missing_exclusion_names_cannot_approve_product_composition` |
| Архивная замена отменяет новые блюда | `PlannerService.replace_entry()`, проверки базы принятия в `save_draft()`/`save_plan()` | `tests/test_plan_history.py::test_archived_replacement_cannot_undo_new_revision` |
| JSONL подменяет неизвестные единицы | `app/services/recipes/importer.py::_default_resolver` конвертирует известные, неизвестные оставляет на review | `tests/test_recipes_import.py::test_jsonl_converts_known_units`, `tests/test_recipes_import.py::test_jsonl_unknown_unit_stays_unmapped_for_review` |
| Алиас выбирает случайный ингредиент | Общий `app/services/recipes/matching.py::IngredientIndex` для JSONL и bundle | `tests/test_recipes_import.py::test_jsonl_ambiguous_alias_requires_review`, `tests/test_catalog_bundle.py::test_ambiguous_alias_does_not_choose_arbitrary_food` |
| CLI рассинхронизирует source | `app/services/recipes/service.py::CatalogService.update_recipe()` запрещает менять пару источника | `tests/test_cli.py::test_recipe_edit_rejects_source_identity_change` |
| Удалённое текстовое пожелание действует скрыто | `week_from_form()` очищает прежние parsed/manual/freeform/unresolved при видимом выборе | `tests/test_web.py::test_menu_selection_discards_hidden_legacy_wishes` |
| CLI пишет одновременно с restore | `database_factory()`/`database_access()` держат shared-lock; restore/migrations exclusive | `tests/test_maintenance_cli.py::test_cli_holds_shared_lock_after_commit_until_command_exits`, `tests/test_maintenance_cli.py::test_restore_excludes_cli_write_until_replacement_finishes` |
| Повторы зависят от порядка периодов | `_history_recipe_ids()` и валидация считают абсолютные даты с обеих сторон | `tests/test_plan_history.py::test_previous_week_history_uses_each_actual_date`, `tests/test_plan_history.py::test_future_accepted_week_blocks_nearby_repeats`, `tests/test_periods.py::test_month_history_uses_last_date_and_future_absolute_offsets` |

**Календарные и семейные проверки:**

```powershell
uv run pytest -q tests/test_periods.py tests/test_profile.py tests/test_recipe_simplification.py
uv run pytest -q tests/test_cli.py::test_cli_period_request_generation_and_last_day_replacement tests/test_web.py::test_calendar_period_web_generation_last_day_replacement_and_history tests/test_web.py::test_settings_change_refreshes_existing_survey_and_preserves_accepted_snapshot tests/test_web.py::test_menu_product_steps_keep_exclusions_and_skip_desired tests/test_web.py::test_menu_replacement_keeps_exclusions_and_original_servings tests/test_web.py::test_menu_period_change_preserves_existing_destination
```

**Регрессии исходного дополнения:**

```powershell
uv run pytest -q tests/test_plan_history.py::test_product_composition_exclusion_survives_saved_revision tests/test_plan_history.py::test_archived_replacement_cannot_undo_new_revision tests/test_plan_history.py::test_previous_week_history_uses_each_actual_date tests/test_plan_history.py::test_future_accepted_week_blocks_nearby_repeats tests/test_shopping.py::test_missing_exclusion_names_cannot_approve_product_composition
uv run pytest -q tests/test_recipes_import.py::test_jsonl_converts_known_units tests/test_recipes_import.py::test_jsonl_unknown_unit_stays_unmapped_for_review tests/test_recipes_import.py::test_jsonl_ambiguous_alias_requires_review tests/test_catalog_bundle.py::test_ambiguous_alias_does_not_choose_arbitrary_food tests/test_cli.py::test_recipe_edit_rejects_source_identity_change tests/test_web.py::test_menu_selection_discards_hidden_legacy_wishes tests/test_web.py::test_menu_ignores_submitted_budget_and_unknown_products_are_atomic
uv run pytest -q tests/test_maintenance_cli.py
```

Без production-изменений достаточно scoped Ruff для реально изменённых тестовых файлов. Если исправлялся код периода/профиля, дополнительно выполнить:

```powershell
uv run ruff check app/services/contracts.py app/services/profile/service.py app/services/planner app/services/shopping/requirements.py app/services/report/renderer.py app/web/forms.py app/web/routes/pages.py app/commands/plan.py tests/test_periods.py tests/test_profile.py tests/test_recipe_simplification.py tests/test_cli.py tests/test_web.py tests/test_plan_history.py tests/test_recipes_import.py tests/test_catalog_bundle.py tests/test_shopping.py
uv run mypy app/services/contracts.py app/services/profile/service.py app/services/planner app/services/shopping/requirements.py app/services/report/renderer.py app/web/forms.py app/web/routes/pages.py app/commands/plan.py
```

**Готово:** все названные параметры и регрессии зелёные после последних изменений; ни одна защита не ослаблена ради получения ready.

### F. Шаг 7: настоящая браузерная приёмка

**Область:** пользовательские страницы, `app/web/static/forms.js`, `ingredient_picker.html`, `replace_form.html`, `menu_grid.html`; исправления только обнаруженных браузером дефектов. `tests/test_web.py` использует TestClient/HTMLParser и JavaScript не исполняет.

1. Создать вне репозитория временный TOML и отдельную временную БД с небольшим проверенным каталогом без магазинов/цен. Задать абсолютные `db_path`, `backup_dir`, `log_dir`, `out_dir`; `automatic_price_refresh=false`. Перед запуском задать `MP_CONFIG` путём этого TOML, не использовать пользовательский `data/mp.db`.
2. Запустить существующую команду `uv run mp serve --host 127.0.0.1 --port 8886` и открыть её в доступном настоящем браузере. В проекте нет готовой pytest/Playwright-команды: не выдумывать её и не подменять браузер TestClient.
3. В настройках сохранить семью и явные ответы об ограничениях/инструментах. В обычном режиме настоящими кликами нажать группу продуктов: выбрать всю группу, снять повторным нажатием, выбрать снова, раскрыть отдельные продукты и снять один. Проверить `aria-pressed` false/true/mixed и счётчик; сохранить, перезагрузить, убедиться в сохранности выбранных ID. Проверить независимость постоянных исключений, периодных исключений и желательных.
4. Пройти исключения, желательные, «Пропустить», период. Проверить реальную очистку прежних желательных и отсутствие семейного ввода, магазина/бюджета/цен. Сформировать и принять 7 дней с 29.12.2026: 21 приём, конец 04.01.2027. Повторить для 31 дня с той же даты: 93 приёма, конец 28.01.2027.
5. В пользовательском режиме раскрыть штатную форму «Заменить блюдо», выбрать последний день, совместимый рецепт и оставить необязательные порции пустыми. Нажать проверку, увидеть отдельный preview; до принятия старое меню неизменно. Принять; остальные слоты, прежние serving counts, даты и длительность сохраняются. Попытка несовместимой замены не меняет принятое меню.
6. Открыть список, сохранить галочку покупки, перезагрузить. Нажать скачивание PDF; убедиться в завершённой загрузке настоящего файла, последней дате, рецепте замены и количестве всех 21/93 приёмов. Проверить читаемый русский текст, повторяемые заголовки и отсутствие выхода текста за печатные поля на всех страницах маленького fixture.
7. Изменить семью/калории/ограничение в настройках и повторить расчёт существующего периода без повторного ввода семьи. Старую ревизию открыть из истории и проверить прежний снимок. На отдельной мигрированной копии открыть старую ценовую историю, список и PDF: настоящие суммы сохраняются, новые цены не запрашиваются.
8. Разрешены чтение DOM, снимки экрана и штатные действия ввода/клика. **Запрещены** скриптовая установка checked/value вместо кликов, ручной dispatch событий, вызов внутренних функций, вставка контролов, изменение DOM или состояния приложения ради видимости успеха. JS-ошибки исследовать, не скрывать.

**Готово:** реально исполнены оба периода, grouped/mixed/deselect/persistence, skip, повторная генерация и замена; сохранены/скачаны проверенные данные. Сервер и собственный браузер остановлены, временные файлы удалены. При браузерной правке повторить соответствующие узлы C/E и scoped Ruff/mypy только её Python-callers, затем браузерный сценарий; прежние клики не засчитывать после новой правки.

### G. Шаг 7: синхронизировать README и спецификации

**Область:** `README.md`, `requirements/README.md`, `requirements/00-project-brief.md`, `01-architecture.md`, `02-data-schemas.md`, `03-implementation-plan.md`, `04-service-recipes.md`, `05-service-prices.md`, `06-service-profile.md`, `07-service-planner.md`, `08-service-shopping.md`, `09-service-report.md`, `11-module-recipe-ingestion.md`.

1. Делать после зелёной приёмки B–F, не объявлять ещё непроверенное реализованным. `requirements/README.md` уже говорит о реализованном приложении и отделённых ценах: сохранить верную классификацию, не возвращать старое «реализация не начата».
2. В основном README убрать оставшиеся противоречия: пример `profile week --budget-rub`, несуществующий `plan reprice`, бюджет/магазин в обычном наборе команд и описание переоценки как основного веб-действия. Показать обычный путь без цен; отдельным разделом оставить реально существующие `prices`/`stores`, `CostService`, `mp prices reprice`, условия настоящих котировок и чтение архива.
3. В `00`, `01`, `03`, `06`, `07`, `08`, `09` заменить действующие требования «только неделя/21 слот», обязательные бюджет/магазин/цены и повторный ввод семьи актуальным процессом. В архитектуре отделить `ShoppingList` от необязательного ценового расчёта; актуальный профиль накладывается при каждом новом расчёте, принятый снимок неизменен.
4. `02` уже описывает `MenuPeriod` и версию 3: согласовать примеры/обязательность ценовых полей с готовым кодом, не менять подтверждённый контракт ради документа. В `04`/`11` сохранить минимальный рецепт, независимый импорт, известные дополнительные поля и правила review.
5. В `05` и ценовых разделах остальных документов явно написать: требования к SKU, упаковкам, магазину, карте, бюджету и резерву относятся к отдельному модулю стоимости и архивным котировкам, не к генерации/принятию обычного меню. Не удалять эти требования и не утверждать неподтверждённую автоматическую цену по карте.
6. Описать резервную копию до миграции, старый ISO-понедельник, версии 1/2/3, ровно 31 день, откат через реальный restore и сохранность истории. Документировать существующие команды и параметры, не примеры несуществующих fixtures/скриптов.
7. После последнего изменения документов выполнить только дешёвую статическую проверку: все названные файлы и относительные ссылки существуют; fence парны; pytest selectors разрешаются чтением/AST; CLI-параметры соответствуют текущим объявлениям Typer, инструменты — `pyproject.toml`. Не запускать приложение/полную suite ради документации.

**Готово:** README, индекс и спецификации одинаково описывают проверенный сценарий без цен, отдельный ценовой модуль и архивную историю; нет противоречащих примеров и выдуманных команд.

## Итоговый критерий завершения

Задачи A–G закрыты последовательно, каждая после последних изменений своей области. Сохранены рецепты, настройки и история; backup и настоящий restore проверены на копии; новые меню на 7/31 день проходят все слои без цен; отделённая стоимость и старые настоящие котировки работают; все восемь исходных MAJOR-регрессий, границы календаря, актуальная семья и настоящие браузерные клики подтверждены свежими результатами. Наличие кода, прежний зелёный запуск или статическое чтение по отдельности этим критерием не являются.
