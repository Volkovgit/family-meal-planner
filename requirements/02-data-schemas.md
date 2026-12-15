# 02. Сущности и контракты — редакция 3

Основная сущность — Recipe. Ingredient и Tool — справочники. MenuRequest — снимок
ответов, MenuPlan — снимок результата. Все JSON читаются через Pydantic
(extra='forbid'); количества — Decimal в виде строк, деньги — целые копейки.
Recipe записывается с schema_version=2 и читает версию 1.
MenuRequest, MenuDraft и MenuPlan записываются с schema_version=3 и читают версии 1/2/3.
Остальные документы, включая ShoppingList, имеют schema_version=1.
Времена UTC ISO 8601 с offset; отображение Europe/Moscow.

## 1. Ingredient и Tool

Ingredient: id, name, unit (g/ml/pcs), department, aliases, allergens, composition_reviewed,
purchase_policy (buy/not_purchased), nutrition_per_100g, density_g_per_ml, grams_per_piece,
source_notes. Неизвестные характеристики nullable. not_purchased требует явной причины
(например, водопроводная вода); наличие дома относится к MenuRequest, не к справочнику.

Tool: id, name, kind (appliance/utensil). Например, oven, stove, pot, pan, blender.
Рецепт перечисляет всё необходимое. Доступность не выводится автоматически из наличия
«обычной кухни»: пользователь отвечает на вопрос об инструментах.

## 2. Recipe — единая карточка

| Поле | Смысл |
|---|---|
| id, revision, status | Идентичность и готовность: raw/needs_review/approved/hidden |
| title_ru, description | Название всего блюда и текстовое описание |
| source | name, source_id, url, fetched_at, content_hash, parser_version, raw_ref |
| ingredients | [{ingredient_id, quantity, unit, original_display, grams_for_nutrition}] на весь базовый рецепт |
| tool_ids | Список обязательных Tool.id; null — неизвестно, [] — явно проверено, что инструмент не нужен |
| steps | Упорядоченные инструкции, согласованные с таблицей ингредиентов |
| base_servings | Подтверждённое число стандартных порций исходного рецепта |
| portion_weight_g | Масса готовой съедобной стандартной порции |
| nutrition | per_100g, per_portion, precision, source_notes; обе формы относятся к готовому блюду |
| metadata | primary_meal, meal_types, tags, total_min, active_min, allergens, diet_tags |
| portion_rules | min, max, step стандартных порций на человека |
| scale_rules | scalable (bool), min, max; подтверждённый диапазон множителя ингредиентов |
| issues, manual_overrides | Неполные поля/причины и ручные поправки с основанием и датой |

Nutrients: {kcal, protein_g, fat_g, carbs_g}; значения Decimal, неотрицательные.
У approved обязательны название, ингредиенты с количеством и единицей, текстовые шаги,
число базовых порций и положительная калорийность готовой порции (`nutrition.per_portion.kcal`).
БЖУ, масса порции, форма на 100 г, точность, инструменты и классификация необязательны.
Неизвестные БЖУ и масса остаются null, не нулём. nutrition.precision = source/estimated/manual/unknown.
Исходные значения для сырых продуктов сохраняются в source_notes/raw_ref, не выдаются за cooked.

Связь: per_portion = per_100g × portion_weight_g / 100, по каждому нутриенту.
Значения хранятся без раннего округления; UI округляет только для показа. Если источник
даёт независимо обе формы с округлением, проверка согласованности учитывает точность
источника; расхождение требует review, а не скрытой замены. Масса готового выхода =
base_servings × portion_weight_g; её нельзя получить простым суммированием сырого веса.

metadata.meal_types ⊆ {zavtrak,obed,uzhin}; primary_meal входит в этот список и используется
для квоты 20/20/20 без двойного зачёта. Без классификации рецепт доступен для всех приёмов,
но не засчитывается в квоту конкретного приёма.
portion_rules и scale_rules необязательны; существующие ограничения сохраняются и соблюдаются.
Если правила отсутствуют, подбор пробует от 0.25 до 3 порций с шагом 0.25; приготовление
масштабируется пропорционально числу порций. Это политика подбора, не сведения из источника.
Для явно заданных правил min≤max, step>0; для scalable=false множитель целый.
Известная длительность сохраняется справочно; она не влияет на фильтрацию и оценку меню.

Старые карточки и вложенные снимки версии 1 читаются без перезаписи: все исходные поля
сохраняются, отсутствующее description становится пустой строкой. Новая редакция записывается
с версией 2. SQLite-схема и архивные JSON при этом не меняются.

Шаги approved не содержат неизменяемых абсолютных количеств ингредиентов, конфликтующих
с масштабированием: «влейте молоко из таблицы ингредиентов», «добавьте половину муки».
Температуры и длительности сохраняются. Исходный текст остаётся в raw_ref. Неразрешённые
числа ингредиентов в шагах — issue, не повод автоматически умножать все числа в тексте.

## 3. MenuRequest — полный снимок анкеты периода

Единый период — `start_date` и `duration_days`, только 7 или ровно 31 последовательный
календарный день; конец включительно равен start_date + duration_days − 1.
`week_key` — производный ключ хранения: ISO-неделя для семи дней с понедельника,
иначе `YYYY-MM-DD-P7` / `YYYY-MM-DD-P31`. Противоречащий датам ключ недопустим.
При чтении старых версий без даты ISO-неделя сохраняет прежний понедельник, длительность 7.
Миграция анкет записывает явный период с резервной копией до изменения; JSON истории неизменен.


```json
{
  "schema_version": 3,
  "start_date": "2026-12-07",
  "duration_days": 7,
  "week_key": "2026-W50",
  "shopping_date": "2026-12-06",
  "members": [
    {"id": "member-1", "label": "Участник 1", "kcal_target": 2200},
    {"id": "member-2", "label": "Участник 2", "kcal_target": 2000}
  ],
  "meals": ["zavtrak", "obed", "uzhin"],
  "meals_per_day": 3,
  "snacks_per_day": 0,
  "snack_max_kcal": null,
  "budget_kopecks": null,
  "budget_overrun_pct": 15,
  "kcal_tolerance_pct": 5,
  "meal_split_pct": {"zavtrak": 30, "obed": 40, "uzhin": 30},
  "allergen_exclusions": [],
  "excluded_ingredient_ids": [],
  "menu_excluded_ingredient_ids": [],
  "desired_ingredient_ids": [],
  "dislikes": [],
  "diet": null,
  "restrictions_answered": true,
  "available_tool_ids": ["stove", "pot", "knife", "board"],
  "tools_answered": true,
  "no_repeat_days": 4,
  "wishes": [],
  "wishes_freeform": "",
  "unresolved_wishes": [],
  "unresolved_wishes_acknowledged": false,
  "on_hand": [{"ingredient_id": 3, "enough": true, "confirmed_for_qty": null, "unit": "g"}],
  "location_query": {"address": "Демонстрационный адрес", "coordinates": null},
  "store_id": null,
  "loyalty_card_enabled": true,
  "seed": 42
}
```

LocationQuery: непустой адрес или координаты {latitude,longitude}; координаты не получают
без действия пользователя. StoreContext сохраняет разрешённую торговую точку и канал.
store_id, loyalty_card_enabled и location_query входят в контракт, но в основном сценарии
не обязательны: `budget_kopecks` по умолчанию null, магазин и PriceSnapshot нужны только
необязательному ценовому расчёту. Меню без котировки валидно; `validate_for_pricing()`
требует бюджет и точку только для явного ценового сценария. Старые версии 1/2 читаются:
отсутствие бюджетных полей или положительный прежний бюджет не блокируют обычный расчёт.
Все участники едят все приёмы дома; состояние cooking не нужно, свежая готовка — инвариант.
`meals_per_day` (3..6, default 3) задаёт число основных приёмов; `snacks_per_day` (0..3, default 0)
добавляет перекусы. При перекусах обязателен `snack_max_kcal` > 0, а их суммарный лимит меньше
суточной цели каждого участника. Дополнительные основные приёмы имеют роль `priem`, перекусы —
`perekus`; слоты дня различаются `(day, meal, slot_index)`. Слоты: основные `duration_days×meals_per_day`
плюс перекусы. Дефолт сохраняет 21/93 слота. Пустой список ограничений/инструментов — ответ только
при соответствующем answered=true.

on_hand — не склад: «пользователь утверждает, что достаточно для этого периода».
confirmed_for_qty хранит объём итоговой потребности периода, для которого это подтверждено;
null означает ожидающее подтверждение. При увеличении потребности подтверждение устаревает.
Уменьшение допустимо в пределах подтверждённого объёма. Между периодами отметки не копируются.

Wishes: ingredient_min {kind, ingredient_group, times, meal}; exclude {kind, ingredient_id};
must_serve {kind, recipe_id, day, meal}. Названия разрешаются в справочник до генерации.
Times считает приёмы. Непонятое показывается и требует явного решения учитывать/пропустить.

ShoppingList отделяет потребность от подбора товаров: needs содержит ingredient_id,
quantity, unit для всех приготовлений; items — реальные количества к покупке с сохранёнными
названиями и отделами. home_items и not_purchased хранят домашние и непокупные ресурсы.
unresolved перечисляет ингредиенты с неизвестной конверсией; исходные количества
сохраняются в needs, принять такое меню нельзя. Здесь нет SKU, магазина или стоимости.


## 4. Цены и покупка (необязательный ценовой модуль)

Раздел описывает отдельный явно вызываемый ценовой модуль и архивные котировки.
Требования к SKU, упаковкам, магазину, карте и бюджету не относятся к генерации или
принятию обычного меню: новые меню основного сценария хранят `price_snapshot=null` и
`basket_quote=null`, а их `shopping_list` содержит реальные количества.

StoreContext: id, chain, external_store_id, address, coordinates, channel, timezone,
resolution_source, resolved_at. Один внешний id может иметь разные каналы, не смешивать.
StoreProduct: sku, name, unit, sale_kind (pack/weighed), pack_qty, price_basis_qty,
min_qty, step_qty, composition, attributes, composition_reviewed.
PriceObservation: store_id, sku, observed_at, valid_until, source, price_kopecks,
price_kind (loyalty/regular/manual), loyalty_applicable, conditions, available,
product_snapshot, idempotency_key. Ручная цена содержит те же условия применимости.
PriceSnapshot: id (hash), as_of, shopping_date, max_age_days, store_context,
loyalty_card_enabled, observations, mappings, missing, stale.

QuotePolicy: budget_kopecks, budget_overrun_pct, on_hand, allergen_exclusions,
excluded_ingredient_ids, diet, loyalty_card_enabled.
BasketQuote: items, home_items, not_purchased, known_total_kopecks, total_kopecks|null,
budget_kopecks, limit_kopecks, overrun_kopecks, budget_status, missing, stale,
home_confirmation_pending, price_snapshot_id, calculation_version.
Budget_status: within_budget/within_allowance/over_limit/unknown. Домашние неподтверждённые
отметки делают расчёт предварительным; их влияние на сумму явно показано.
Item: ingredient_id, sku, name, department, unit, needed_qty, purchase_qty, package_count,
sale_kind, leftover_qty, cost_kopecks, observation_id, price_kind, product_snapshot.
HomeItem: ingredient_id, needed_qty, unit, confirmed_for_qty, confirmation_status.
Галочка куплено отдельна от on_hand и не вычитает стоимость из принятой закупки.

## 5. MenuDraft и MenuPlan

MenuEntry: day 0..duration_days−1 (максимум 30), meal, slot_index (default 0), recipe_id,
recipe_revision, recipe_scale, cooked_servings, unused_servings, portions
[{member_id, servings, weight_g, nutrients}], ingredients, total_min, active_min.
Количества ingredients уже умножены на scale и относятся к одному свежему приготовлению.
Участники могут получить разные portions одного рецепта.

MenuDraft: kind='draft', schema_version, request_snapshot, entries (до slot_count DraftEntry),
recipe_snapshots, shopping_list, price_snapshot|null, quote|null, issues, validation, provenance.
DraftEntry допускает recipe_id=null и portions=null: незаполненный слот не является
нулевым питанием. Неизвестные итоги nullable. Черновик можно сохранить и показать/PDF
с пометкой; принять его как готовое меню нельзя.

MenuPlan: kind='plan', schema_version, week_key, revision, request_snapshot,
recipe_snapshots, shopping_list, price_snapshot|null, history_snapshot, entries (slot_count полных MenuEntry),
basket_quote|null, validation, provenance, created_at. Все `duration_days × (meals_per_day + snacks_per_day)`
слота уникальны по `(day, meal, slot_index)` и заполнены; при дефолте это 21/93.
Есть известные КБЖУ, нужные инструменты, полный список продуктов и подтверждённые on_hand.
Котировка и снимок цен необязательны: новое меню основного сценария сохраняется с
`price_snapshot=null` и `basket_quote=null`, а архивная котировка, если она есть, читается
из снимка без пересчёта. Обязательны они только в явном ценовом сценарии `CostService`.
provenance: algorithm_version, seed, input_hash, длительность, mode, trace бюджета. Снимок
содержит всё для показа/PDF без перечитывания текущих рецептов, профиля или цен.
Старый документ без shopping_list читается без изменения сохранённого JSON: потребность
восстанавливается из его entries и recipe_snapshots, не из актуального каталога.

Результат подбора: status = ready/needs_home_confirmation/needs_data/no_solution_found/
timed_out/invalid_request; plan|null, draft|null, reasons, diagnostics.
Только ready даёт MenuPlan. Подтверждение домашних количеств запускает быструю повторную
валидацию черновика и обновляет снимок запроса, а не молча принимает условный бюджет.

## 6. Хранение SQLite

Не вводить таблицы CookBatch/plan_items и проекции сумм: сущности меню хранятся в снимке.
JSON-ссылки на Ingredient и Tool проверяет каталог. Рецепты/справочники с существующими
ссылками физически не удалять. Исторический снимок сохраняет старую редакцию данных.

```sql
CREATE TABLE ingredients (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  document_json TEXT NOT NULL
);
CREATE TABLE tools (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  document_json TEXT NOT NULL
);
CREATE TABLE recipes (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  source_id TEXT NOT NULL,
  revision INTEGER NOT NULL CHECK(revision > 0),
  status TEXT NOT NULL CHECK(status IN ('raw','needs_review','approved','hidden')),
  document_json TEXT NOT NULL,
  UNIQUE(source,source_id)
);
CREATE INDEX idx_recipe_status ON recipes(status);
CREATE TABLE stores (
  id INTEGER PRIMARY KEY,
  chain TEXT NOT NULL,
  external_store_id TEXT NOT NULL,
  channel TEXT NOT NULL,
  context_json TEXT NOT NULL,
  UNIQUE(chain,external_store_id,channel)
);
CREATE TABLE ingredient_map (
  ingredient_id INTEGER NOT NULL REFERENCES ingredients(id),
  store_id INTEGER NOT NULL REFERENCES stores(id),
  sku TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('candidate','confirmed','rejected')),
  review_json TEXT NOT NULL,
  PRIMARY KEY(ingredient_id,store_id,sku)
);
CREATE TABLE price_observations (
  id INTEGER PRIMARY KEY,
  store_id INTEGER NOT NULL REFERENCES stores(id),
  sku TEXT NOT NULL,
  observed_at TEXT NOT NULL,
  price_kopecks INTEGER NOT NULL CHECK(price_kopecks >= 0),
  idempotency_key TEXT NOT NULL UNIQUE,
  document_json TEXT NOT NULL
);
CREATE INDEX idx_price_lookup ON price_observations(store_id,sku,observed_at);
CREATE TABLE family_profile (
  id INTEGER PRIMARY KEY CHECK(id=1),
  version INTEGER NOT NULL CHECK(version > 0),
  document_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE week_requests (
  id INTEGER PRIMARY KEY,
  week_key TEXT NOT NULL UNIQUE,
  version INTEGER NOT NULL CHECK(version > 0),
  document_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE plans (
  id INTEGER PRIMARY KEY,
  week_request_id INTEGER NOT NULL REFERENCES week_requests(id),
  request_version INTEGER NOT NULL,
  revision INTEGER NOT NULL CHECK(revision > 0),
  state TEXT NOT NULL CHECK(state IN ('draft','accepted','superseded')),
  is_active INTEGER NOT NULL DEFAULT 0 CHECK(is_active IN (0,1)),
  snapshot_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  CHECK(is_active=0 OR state='accepted'),
  UNIQUE(week_request_id,revision)
);
CREATE UNIQUE INDEX idx_active_plan ON plans(week_request_id) WHERE is_active=1;
CREATE TABLE shopping_checks (
  plan_id INTEGER NOT NULL REFERENCES plans(id),
  ingredient_id INTEGER NOT NULL REFERENCES ingredients(id),
  bought INTEGER NOT NULL DEFAULT 0 CHECK(bought IN (0,1)),
  PRIMARY KEY(plan_id,ingredient_id)
);
CREATE TABLE jobs_log (
  id INTEGER PRIMARY KEY,
  job TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('running','ok','partial','error','cancelled')),
  started_at TEXT NOT NULL,
  finished_at TEXT,
  details_json TEXT NOT NULL
);
```

Принятие нового MenuPlan, смена активной ревизии и состояние покупки — одна транзакция.
MenuDraft сохраняется state=draft, is_active=0. Принимать только MenuPlan после валидации
и проверки request_version. Изменение профиля не изменяет старые запросы. Новая анкета
периода создаётся с новыми on_hand без автоматических отметок. Изменение рецепта/цены
не переписывает планы; явная переоценка и замена — новая ревизия. Наблюдения цен append-only.
