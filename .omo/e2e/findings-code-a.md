# Анализ кода: дефекты планировщика (группа A)

> Аналитический отчёт. Код не правился, сервер/БД/pytest не запускались. Только чтение.

## Резюме (кратко)

| # | Вердикт | Корень |
|---|---|---|
| 1 | **ДЕФЕКТ** (данные/UX) | `app/services/recipes/seed_tools.py:30` пресеты покрывают 12 id, рецепты требуют 41 id |
| 2 | **ДЕФЕКТ** (лимит не настраивается + запас 0.6 с) | `app/services/planner/service.py:119-121` и `search.py:414` — жёсткий `min(30.0, …)` |
| 3 | **ДЕФЕКТ** (список не фильтруется; сервер ловит поздно и невнятно) | `app/web/routes/pages.py:491` (`list_recipes(status="approved")`) + `replace_form.html:7` |
| 4 | **НЕ ДЕФЕКТ** (защита есть); артефакт теста + 1 мелочь | `pages.py:545-547` compare-and-set; «checked=0» — тест не ставил галочку |
| 5 | **ДЕФЕКТ** (нет валидации непустоты/KBJU в контрактах) | `app/services/contracts.py:157,267` + `recipes/service.py:43-61` |

---

## 1. Пресеты кухонной техники дают 0 выполнимых рецептов

- **Механизм (по шагам):**
  1. Пресеты — константа в коде: `SEED_TOOL_PRESETS` (`app/services/recipes/seed_tools.py:30-37`): «Базовая кухня» = 6 id, «С духовкой» = 9 id, «Минимум» = 3 id — **все id только из 12 «сеяных»** `SEED_TOOLS` (`seed_tools.py:15-28`: oven, stove, pot, pan, blender, knife, board, baking_dish, multicooker, microwave, whisk, colander).
  2. `pages.py:159` передаёт `SEED_TOOL_PRESETS` в шаблон, `profile_fields.html:32` рендерит кнопки `<button data-preset="stove,pot,pan,knife,board,colander">`.
  3. Клик по пресету — `app/web/static/forms.js:65-71`: `inputs.forEach(input => input.checked = ids.has(input.value))`, т.е. **полный пересброс**: всё вне списка пресета снимается.
  4. Рецепты из бандлов (`data/seed/initial_*.json`, `household-rte-sample.json`, `real_catalog.documents.json`) требуют **41 уникальный** tool_id; из них **29 не входят в `SEED_TOOLS`** вообще: measuring_cup (57 рецептов), measuring_spoons (57), mixing_spoon (40), kitchen_scale (37), lid (28), bowl (25), grater (25), draining_container (16), spoon (14), spatula (11), refrigerator (10), baking_tray (5), oven_gloves (5), can_opener (4), foil (4), masher (3), food_thermometer (2), broiler (2), parchment (2), serving_plate (2), slotted_spoon (2), baking_sheet (2), airtight_container (1), towel (1), two_frying_pans (1), cooling_rack (1), paper_towel (1), vegetable_brush (1), sieve/mixing_bowl/food_processor (real_catalog).
  5. Фильтр требует **все** tool_ids рецепта: `filtering.py:71-73` — `missing = [t for t in recipe.tool_ids or [] if t not in available_tools]` → `return f"tool_missing:{missing[0]}"`. Один отсутствующий «стакан» отбрасывает рецепт целиком.
  6. Замер по бандлам: для каждого из трёх пресетов — `tool_missing` **60 из 67** рецептов, проходят только **7** (это `real_catalog.documents.json`, но у них `status="needs_review"` → отсекаются раньше по `filtering.py:58-59` как `not_approved`). Итог: `by_meal` пуст для всех трёх приёмов → 0.
  7. При пустом `by_meal` `search.py:444-452` возвращает `no_solution_found` с текстом `f"Нет подходящих рецептов на {_MEAL_LABELS[meal]}; причины исключения: " + counts`. Текст «нет нужной кухонной техники — 60» = `_EXCLUSION_LABELS["tool_missing"]` (`search.py:67`) + счётчик `exclusion_counts` (`search.py:435-437`), рендер `generate_result.html:24` (`<li class="warn">`).
  8. Валидации «пресет обязан оставлять хотя бы один рецепт» **нет нигде**: `shared_fields` (`forms.py:43-49`) проверяет только «известный id» и согласованность с `tools_answer`; сам список пресетов — константа без сверки с каталогом.

- **Корень:** `app/services/recipes/seed_tools.py:30` (`SEED_TOOL_PRESETS`), следствие в `app/web/static/forms.js:65-71` + `app/services/planner/filtering.py:71`.
- **Код:**
  ```
  # seed_tools.py:30
  SEED_TOOL_PRESETS = {"Базовая кухня": ["stove","pot","pan","knife","board","colander"], ...}
  # filtering.py:71-73
  missing = [t for t in recipe.tool_ids or [] if t not in available_tools]
  if missing: return f"tool_missing:{missing[0]}"
  ```
- **Пользовательский эффект:** нажатие любой кнопки-пресета на `/setup` делает генерацию **невозможной** при любых данных; пользователь видит «Не удалось составить меню» и «нет нужной кухонной техники — 60», без подсказки, что причина — сам пресет.
- **Дефект / ожидаемое поведение:** **дефект** (рассогласование данных: пресеты описывают 12 инструментов, каталог рецептов — 41; 29 id не выбираемы в UI вообще). Ожидаемо: пресеты собираются из реального справочника `Tool` (или хотя бы покрывают весь словарь), и/или фильтр не считает измерительную утварь (measuring_cup/spoons/scale) отдельным «наличием».
- **Дополнительно (второй, более мелкий дефект):** счётчик причины строится по **всему** каталогу (`exclusion_counts` в `search.py:435`, до разбивки по приёмам), поэтому в сообщении «Нет подходящих рецептов на завтрак» число 60 относится ко всем приёмам сразу — цифра не отражает завтрак.
- **Предложение:** генерировать `SEED_TOOL_PRESETS` из справочника `Tool` либо расширить их до всех id, встречающихся в бандлах; добавить серверную проверку «выбранный набор оставляет ≥1 рецепт на каждый приём» с понятным сообщением; счётчики причин считать per-meal.

---

## 2. Генерация на 31 день не укладывается в лимит

- **Механизм (по шагам):**
  1. Значения заданы в `app/config.py:37-40` (`DEFAULTS`): `planner_deadline_s = 30.0`, `planner_budget_phase_s = 20.0`, `beam_width = 40`, `max_candidates_per_meal = 20`. Те же числа в `config.toml:11-14` и `.omo/e2e/config-e2e.toml` (там ключи не переопределены, действуют дефолты).
  2. `PlannerService.generate_for_week` (`service.py:119-121`) считает `total_deadline = min(30.0, deadline_s или planner_deadline_s)` — **жёстко зашитый потолок 30 с**, конфиг не может его увеличить.
  3. Дальше `generate(...)` (`search.py:414`): `deadline = start + min(30.0, max(0.0, deadline_s))` — ещё один такой же потолок.
  4. `budget_phase_s` выглядит как «20 с на ценовую фазу», но: `budget_deadline = min(start + budget_phase_s, deadline) if prices is not None else deadline` (`search.py:842`). В основном веб-потоке `PlannerService._pricing_enabled = False` (`service.py:76`), `prices` всегда `None` → **`budget_phase_s` не используется вообще**; `planner_budget_phase_s` мёртвый ключ для штатного пути.
  5. Время растёт линейно по слотам: `slots = [(day, meal) for day in range(duration) for meal in meals]` (`search.py:515`), внешний цикл `for slot_idx in range(n_slots)` (`search.py:807`), внутри — `beam_width`(40) состояний × до `max_candidates_per_meal`(20) рецептов × до `_MAX_COMBOS`(96) комбинаций порций, плюс на каждый шаг `expand` пересчитывает `remaining_bounds`/`future_days_possible` по тем же пулам. 21 слот → 93 слота = **×4.43** работы при том же бюджете времени.
  6. Замеры в репозитории (`.omo/e2e/long-period-result.json`): 31 день — `elapsed_s = 29.39`, 7 дней — `elapsed_s = 5.53` на том же каталоге (≈5.3×), т.е. 31-дневный расчёт упирается в 30-секундную стену с запасом ~0.6 с.
  7. По истечении бюджета `search()` возвращает `(None, best, True)` (`search.py:808-809`); `generate` собирает `_partial_draft(best_state, …)` (`search.py:877-878`) и `PlanResult(status="timed_out", draft=…, reasons=[...])` (`search.py:916-919`). Причины: «Меню не составлено: заполнено N из M приёма. Это черновик…» + «Время поиска истекло. Повторите расчёт; ограничения остаются без изменений.» Пользователь видит статус `Время расчёта закончилось` (`generate_result.html:14`).
  8. Черновик **остаётся**: `_generate_week` → `_persist_result` → `save_draft(...)`, `state='draft'`, затем редирект `/preview?id=…` (`pages.py:328-331`). Частичное меню показывается под спойлером «Частичный черновик: N из M приёма» (`generate_result.html:30`), кнопки «Принять» нет (только при `status == 'ready'`, строка 66).
  9. Отдельно: ранний выход «нет рецептов на приём» (`search.py:452`) возвращает `no_solution_found` **без** `draft`, поэтому в этом случае ничего не сохраняется — зато финальная `validate_menu` и `_persist_result` **не ограничены дедлайном**: проверка `time.monotonic()` есть только внутри `search()` (строки 808, 833), а `evaluate()` → `validate_menu` (93 записи) и `save_draft` после неё идут без контроля времени, что противоречит спеке 07 §55 «Общий deadline 30 с, включая проверку».

- **Корень:** `app/services/planner/service.py:119-121` (потолок 30 с) + `app/services/planner/search.py:414` (второй потолок) + `search.py:842` (`budget_phase_s` не применяется без цен).
- **Код:**
  ```python
  # service.py:119-121
  total_deadline = min(30.0, deadline_s if deadline_s is not None else float(DEFAULTS["planner_deadline_s"]))
  # search.py:414
  deadline = start + min(30.0, max(0.0, deadline_s))
  ```
- **Пользовательский эффект:** 31-дневный расчёт либо еле успевает (29.4 из 30 с, без запаса), либо обрывается по времени и отдаёт частичный черновик на 40–90 из 93 приёмов; увеличить `planner_deadline_s` в `config.toml` нельзя — код всё равно режет до 30 с.
- **Дефект / ожидаемое поведение:** **дефект**. Ожидаемо: (а) лимит из конфига реально применяется (или документировано, что 30 с — жёсткий предел по спеке 07, но тогда бюджет должен масштабироваться по слотам), (б) `planner_budget_phase_s` не должен выглядеть рабочим ключом в штатном пути, (в) дедлайн включает финальную валидацию.
- **Предложение:** убрать двойной `min(30.0, …)` (оставить один источник истины — `planner_deadline_s`); считать дедлайн пропорционально `slot_count`, а не константой; при `timed_out` показывать пользователю, что часть меню собрана и что именно осталось; перенести `validate_menu`/`save_draft` под общий бюджет.

---

## 3. Список замены не фильтруется по типу приёма пищи

- **Механизм (по шагам):**
  1. `/plan` собирает контекст в `_plan_context`, а список рецептов для формы подставляет отдельно: `pages.py:491` — `context["recipes"] = CatalogService(session).list_recipes(status="approved")` — **весь одобренный каталог, без фильтра по приёму** (в `/preview` то же: `pages.py:377`).
  2. `replace_form.html:7` рисует `<select name="recipe_id">` по этому списку и сама подписывает опции `{{ recipe.meals | join(', ') }}` — то есть пользователю видно «/ zavtrak», но опция всё равно доступна для «Ужин».
  3. POST `/replace` (`pages.py:495-526`) читает `day`, `meal`, `recipe_id`; проверяет только `meal not in MEALS` (`:519`) и «слот найден» (`service.py:403-404`). Соответствие `recipe.meals` не проверяется — `replace_entry` (`service.py:376-445`) сразу зовёт `build_entry(recipe, day, meal, member_servings)` (`service.py:413`).
  4. Ошибка ловится **поздно**, только финальным `validate_menu`: `validate.py:101-109` — `entry.meal not in recipe.meals` → `ValidationIssue(code="recipe_incomplete", message="рецепт id=N непригоден для слота")`. Код входит в blocking-набор `service.py:513-519`.
  5. Ответ пользователю: не 4xx, а `PlanResult(status="no_solution_found")` с `reasons=["рецепт id=N непригоден для слота", ...]`. Далее `_replace` → `_persist_result` (`pages.py:523`) — раз `result.draft` не None, **бракованный черновик сохраняется** (`save_draft`), и браузер уходит 303 на `/preview?id=…`, где заголовок «Не удалось составить меню на 7 дней» и строка «рецепт id=2 повторяется раньше 2 дней» (наблюдаемо в `.omo/e2e/scenario_replace_and_revision.json:30-34`). То есть сервер отвечает 200 и молча плодит черновик-ревизию.
  6. Замер: в сессии 2028-W02 из 60 опций 19 — рецепты, помеченные только `zavtrak` (`.omo/e2e/scenario_semantics.json:35-37`: `breakfast_only_count: 19, total: 60`) — они предлагаются и для ужина.
  7. Побочно: в UI замена проверяется и по калориям/повторам, поэтому даже «правильный по типу» рецепт часто даёт тот же красный экран («день 1: 1260.00 ккал при цели 1400 (±5%)») — сообщения сырые, без объяснения, что делать.

- **Корень:** `app/web/routes/pages.py:491` (и `:377`) — рецепты для замены не фильтруются по `meal`; `replace_form.html:7`; серверная проверка только в `app/services/planner/validate.py:104` и слишком поздно.
- **Код:**
  ```python
  # pages.py:491
  context["recipes"] = CatalogService(session).list_recipes(status="approved")
  # validate.py:101-109
  if recipe.approval_issues() or recipe.status != "approved" or entry.meal not in recipe.meals:
      issues.append(ValidationIssue(code="recipe_incomplete", message=f"рецепт id={recipe.id} непригоден для слота", ...))
  ```
- **Пользовательский эффект:** в списке замены видны блюда «не для этого приёма»; выбор такого блюда не отклоняется, а превращается в «Не удалось составить меню» с технической строкой; в базе остаётся лишняя ревизия-черновик.
- **Дефект / ожидаемое поведение:** **дефект** (двухслойный): (а) список не фильтруется по выбранному приёму — ожидаемо `recipe_id` только из `recipes` с `meal in recipe.meals`; (б) серверная валидация есть, но возвращает 200 и сохраняет заведомо непригодный черновик вместо явного 400/409 «рецепт не подходит для ужина».
- **Предложение:** в `/plan` и `/preview` передавать рецепты с фильтром по приёму (или группировать/отключать неподходящие опции на клиенте по `data-meal`); в `replace_entry` — ранняя проверка `meal in recipe.meals` с `ValueError` → 400 до построения черновика; не сохранять черновик, если замена отклонена структурной проверкой.

---

## 4. Галочки в списке покупок

- **Механизм (по шагам):**
  1. `shopping.html:26` на каждую позицию кладёт скрытые `plan_id`, `ingredient_id`, `previous` = `'1' if checks.get(id) else '0'` (состояние **на момент рендера**) и чекбокс `name="bought"` без атрибута `value` (браузер шлёт `on`) + кнопку.
  2. `POST /shopping/check` (`pages.py:538-548`) делает compare-and-set: `if checks.get(ingredient_id, False) != (text(form,"previous") == "1"): raise HTTPException(409, "Галочка уже изменена; обновите список")`, затем `set_shopping_check(..., text(form,"bought") == "on")`.
  3. `set_shopping_check` (`service.py:448-465`) проверяет, что ингредиент есть в покупной части плана (`MenuPlan`), и upsert-ит строку `ShoppingCheckRow`. Отдельного журнала ревизий у отметки нет; перенос между ревизиями — `save_plan` (`service.py:215-236`, по спеке 08 §4, признак `shopping_checks_reset`, уведомления нет).
  4. Устаревшая страница (другая вкладка / кнопка «назад»): `previous` не совпадёт с БД → 409 и **страница ошибки**, а не возврат к списку с пояснением; состояние не перезаписывается — то есть «перещёлкнуть» чужое изменение нельзя.
  5. Двойная отправка одного и того же тела (двойной клик до редиректа): первая запись ставит `bought=1`, вторая приходит с `previous=0` и падает в 409 — пользователь видит «Не удалось выполнить действие», хотя его действие по сути применилось.
  6. Гонка двух одновременных запросов (две вкладки, оба `previous=0`): оба проходят сверку (read-then-write в разных сессиях, единственная защита — `UniqueConstraint`/upsert), последняя запись побеждает → одно изменение может потеряться. На loopback и при ручном использовании — теоретический сценарий.
  7. Артефакт теста: в `.omo/e2e/scenario_semantics.json:27-33` «галочка покупки: первая отправка» = 200, «галочка сохранена после перезагрузки» = `checked: 0`. В `s05_semantics.py:80-86` тест взял `new URLSearchParams(new FormData(f))` **не отметив чекбокс**, поэтому `bought` в теле отсутствует → сервер корректно записал `False`. Это **не дефект приложения**. А в `s06_replace.py:90-97` и `scenario_replace_and_revision.json:48-52` та же проверка с реальным `.check()` даёт `after: 1, after_reload: 1` — сохранение работает.

- **Корень:** `app/web/routes/pages.py:545-547` (compare-and-set, 409) + `app/web/templates/shopping.html:26-27`; `app/services/planner/service.py:448-465`.
- **Код:**
  ```python
  if checks.get(ingredient_id, False) != (text(form, "previous") == "1"):
      raise HTTPException(409, "Галочка уже изменена; обновите список")
  service.set_shopping_check(plan_id, ingredient_id, text(form, "bought") == "on")
  ```
- **Пользовательский эффект:** обычное «отметил → сохранил → перезагрузил» работает. Но двойной клик или устаревшая вкладка дают страницу ошибки с разговорным текстом, и непонятно, применилась ли отметка.
- **Дефект / ожидаемое поведение:** **в основном не дефект** — защита от «перещёлкивания» реализована верно, «checked: 0» в отчёте — артефакт теста (чекбокс не был отмечен). Реальные мелочи: (а) двойная отправка должна быть идемпотентной (если `bought` совпадает с текущим состоянием — 303 без ошибки, а не 409); (б) текст «Галочка уже изменена…» — разговорный и без указания, что делать; (в) гонка двух одинаковых `previous` не защищена версией строки.
- **Предложение:** при `previous`-конфликте, но совпадающем целевом значении — тихо редиректить (идемпотентность); при реальном конфликте возвращать тот же список с баннером «отметка изменена в другой вкладке, состояние обновлено», а не отдельную страницу ошибки; в тексте — «Отметка изменилась в другой вкладке».

---

## 5. Пустые значения в админке

- **Механизм (по шагам):**
  1. Примеры документов для форм «Добавить» содержат **пустые ключевые поля**: `pages.py:571-576` — `Ingredient(id=0, name="", unit="g", department="прочее")`, `Recipe(..., title_ru="", source=SourceRef(name="manual", source_id=""))`, `Tool(id="", name="")`. Шаблон `catalog.html:30-35` подставляет этот JSON в `textarea` и кнопку «Добавить» — то есть **пустое имя отправляется по умолчанию одним кликом**.
  2. Валидации на уровне контрактов нет: `Ingredient.name: str` (`contracts.py:157`) без `min_length`/`strip`-валидатора; `Recipe.title_ru: str` (`contracts.py:267`) — тоже; `Tool.id/name: str` (`contracts.py:172-173`) — тоже. Ни `field_validator`, ни `model_validator` на непустоту (единственные полевые проверки в `Doc` — `schema_version` и `kcal_tolerance_pct`, `contracts.py:35-44`).
  3. `CatalogService.add_ingredient` (`recipes/service.py:43-52`) не проверяет ничего, кроме дубля по id, и пишет `name` в колонку `IngredientRow.name TEXT NOT NULL UNIQUE` (`db/models.py:26`). Пустая строка — валидное значение NOT NULL → **первый ингредиент с пустым именем сохраняется**. Второй такой же упирается в UNIQUE → `IntegrityError` → 409 «Данные уже изменены или такое значение существует» (наблюдено в `.omo/e2e/scenario_admin_and_errors.json:19-23`).
  4. `update_ingredient` (`service.py:54-61`) тоже без проверки: существующий продукт можно переименовать в пустую строку, и это разойдётся с `document_json`.
  5. Для рецепта защита есть, но только «пост-фактум»: `Recipe.approval_issues()` (`contracts.py:297-344`) содержит `if not self.title_ru.strip(): "нет названия"`, `if self.nutrition.per_portion is None: …`, `elif kcal <= 0: "kcal на порцию должен быть > 0"`, проверки шагов/порций/согласованности КБЖУ и «абсолютных количеств в шагах». Но `Nutrients.kcal: Dec = Field(ge=0)` (`contracts.py:118`) **пропускает 0**, а `add_recipe`/`update_recipe` (`service.py:82-126`) лишь понижают `approved → needs_review` и складывают причины в `issues`; в статусе `needs_review` карточка с пустым названием и `kcal=0` **спокойно сохраняется в каталог** (сценарий `scenario_admin_and_errors.json:33-37`: ответ 200, страница каталога).
  6. `approve_recipe` (`service.py:128-141`) — единственная реальная «стена»: `raise ValueError(f"recipe id=… нельзя утвердить: {problems}")`. Но её обходит прямой JSON-редактор: `/catalog/{kind}` (`pages.py:587-631`) при `expected` пустом вызывает `service.add_recipe(recipe)` с любым `status` из JSON; `add_recipe` переводит в `needs_review` только если статус `approved` **и** есть проблемы — то есть если в JSON `status: "approved"` и проблем нет, рецепт сразу approved. А `Ingredient`/`Tool` вообще без гейта.
  7. Что попадает в каталог и дальше в UI: ингредиент с `name=""` → пустая строка в `/setup` и в списке покупок (`requirements.py:116`: `name=ingredient.name`), `_group_id` (`preferences.py:104-117`) уводит его в «Другие продукты», `department=""` — в отдел `""` (заголовок раздела в `shopping.html:21` будет пустым). Рецепт с пустым названием — «#N » в `catalog.html:13` и пустой `<summary>`/заголовок карточки.

- **Корень:** `app/services/contracts.py:157` (`Ingredient.name`), `:267` (`Recipe.title_ru`), `:118` (`Nutrients.kcal` `ge=0`), `:172-173` (`Tool.id`/`name`); `app/services/recipes/service.py:43-61` (нет гейта для ингредиентов); `app/web/routes/pages.py:571-576` (примеры с пустыми значениями прямо в форме).
- **Код:**
  ```python
  # contracts.py:154-158
  class Ingredient(Doc):
      id: int
      name: str          # без min_length / strip
  # recipes/service.py:43-46
  def add_ingredient(self, ingredient: Ingredient) -> Ingredient:
      if self._s.get(IngredientRow, ingredient.id) is not None:
          raise ValueError(...)
  ```
- **Пользовательский эффект:** в каталоге появляются продукты и карточки без названия; пустая строка видна в списке покупок и в выборе продуктов; второе «Добавить» с пустым именем даёт необъяснимый 409 вместо «укажите название».
- **Дефект / ожидаемое поведение:** **дефект**. Ожидаемо: `name`/`title_ru`/`Tool.id` имеют `min_length=1` + `strip()` (или `model_validator` «не пусто»), `kcal` на порцию — `gt=0` на уровне контракта для уже сохранённого рецепта; «Добавить» с пустым значением отклоняется сообщением «Укажите название», а не записью в БД и последующим UNIQUE-409. При этом само правило «нужен review перед approved» — штатное (`04 §5`), его не трогаем; дефект именно в том, что ингредиенты/инструменты проходят вообще без проверки, а пустые примеры стоят в форме по умолчанию.
- **Предложение:** добавить `min_length=1`/`strip`-валидаторы в `Ingredient.name`, `Recipe.title_ru`, `Tool.id/name`; в примерах `pages.py:571-576` — непустые плейсхолдеры; в `add_ingredient`/`add_tool` — те же `approval_issues`-подобные проверки; для `kcal` — `Field(gt=0)` в `per_portion`-контексте либо явный отказ сохранять карточку с `kcal<=0`.
