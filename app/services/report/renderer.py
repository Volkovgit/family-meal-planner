"""PDF-отчёт меню и закупки по 09-service-report.

Вход — только снимок (MenuPlan/MenuDraft): отчёт не выбирает рецепты,
не считает закупку и не читает текущие цены/каталог.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, PackageLoader, select_autoescape

from app.config import load_settings, setup_native_libs
from app.log import get_logger
from app.services.contracts import (
    Ingredient,
    MenuDraft,
    MenuEntry,
    MenuPlan,
    Nutrients,
    PriceObservation,
    QuoteItem,
    RecipeSnapshot,
)
from app.services.shopping.requirements import menu_unresolved_reasons, shopping_list_for
from app.text import department_label, department_rank, shop_quantity

log = get_logger(__name__)

MEAL_RU = {"zavtrak": "Завтрак", "obed": "Обед", "uzhin": "Ужин", "perekus": "Перекус"}
# Версия формата PDF входит в хэш кэша: после правки рендера старые файлы не отдаются.
PDF_FORMAT_VERSION = "2026-12-19.2"
CHECKBOX = "☐"
CHECKED_BOX = "☑"


UNKNOWN = "неизвестно"
PRICE_KIND = {"loyalty": "по карте", "regular": "обычная", "manual": "ручная"}
PRECISION = {
    "source": "данные источника",
    "estimated": "оценка",
    "manual": "ручная",
    "unknown": UNKNOWN,
}


@dataclass(frozen=True)
class Table:
    title: str
    headers: tuple[str, ...]
    rows: Sequence[tuple[str, ...]]


@dataclass(frozen=True)
class RecipeCard:
    title: str
    details: list[str]
    preparations: list[tuple[str, list[str]]]
    steps: list[str]
    long: bool


@dataclass(frozen=True)
class Report:
    title: str
    draft: bool
    summary: list[tuple[str, str]]
    grid: list[list[tuple[str, list[str]]]]
    days: list[str]
    slots: list[str]
    daily: Table
    cards: list[RecipeCard]
    shopping: list[Table]
    notices: list[str]


def _number(value: Decimal | None, places: int = 2) -> str:
    """Число по-русски с запятой; лишние нули срезаются (E2E-11).

    Округление до `places` знаков убирает «хвосты» Decimal (`8.9000000000000000000000000`).
    """
    if value is None:
        return UNKNOWN
    quantized = value.quantize(Decimal(1).scaleb(-places))
    text = f"{quantized:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


_UNIT_SUFFIX = {"g": "г", "ml": "мл", "pcs": "шт."}
_UNIT_PLACES = {"g": 2, "ml": 2, "pcs": 2}


def _fmt_qty(value: Decimal | None, unit: str) -> str:
    if value is None:
        return UNKNOWN
    suffix = _UNIT_SUFFIX.get(unit, unit)
    return f"{_number(value, _UNIT_PLACES.get(unit, 2))} {suffix}"


def _purchase_text(item: QuoteItem) -> str:
    """«4500 г; 5 упак. по 900 г» для фасованного, «400 г; развес; минимум 100 г» для весового (E2E-28)."""
    if item.sale_kind == "pack":
        return f"{_fmt_qty(item.purchase_qty, item.unit)}; {item.package_count} упак."
    return f"{_fmt_qty(item.purchase_qty, item.unit)}; развес"


def _shop_purchase_text(item: QuoteItem, ingredient: Ingredient | None) -> str:
    """«Купить» в списке покупок: количество как в вебе + фасовка/развес (P1-02)."""
    amount = shop_quantity(item.purchase_qty, item.unit, ingredient)
    if item.sale_kind == "pack":
        return f"{amount}; {item.package_count} упак."
    return f"{amount}; развес"


def _department_order(departments: Iterable[str]) -> list[str]:
    """Единый порядок отделов как в веб-витрине; неизвестные — в конец (P1-02)."""
    return sorted(dict.fromkeys(departments), key=department_rank)


def _fmt_rub(kopecks: int | None) -> str:
    if kopecks is None:
        return UNKNOWN
    return f"{Decimal(kopecks) / 100:,.2f} ₽".replace(",", " ")


def _fmt_kcal(value: Decimal | None) -> str:
    return UNKNOWN if value is None else str(value.quantize(Decimal("1")))


def _time(value: int | None) -> str:
    return UNKNOWN if value is None else f"{value} мин"


def _nutrients(value: Nutrients | None) -> str:
    if value is None:
        return UNKNOWN
    macros = [
        UNKNOWN if amount is None else _number(amount.quantize(Decimal("0.1")))
        for amount in (value.protein_g, value.fat_g, value.carbs_g)
    ]
    return f"{_fmt_kcal(value.kcal)} ккал; Б {macros[0]} / Ж {macros[1]} / У {macros[2]} г"


def _date(value: datetime) -> str:
    return value.astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M")


def _date_only(value: date) -> str:
    """Дата без времени по-русски: «06.12.2026» (E2E-28)."""
    return value.strftime("%d.%m.%Y")


def _plural(value: int, one: str, few: str, many: str) -> str:
    """Русское склонение без фильтра Jinja: «7 дней», «31 день» (E2E-19, E2E-24)."""
    remainder_100 = abs(value) % 100
    remainder_10 = abs(value) % 10
    if 11 <= remainder_100 <= 14:
        word = many
    elif remainder_10 == 1:
        word = one
    elif 2 <= remainder_10 <= 4:
        word = few
    else:
        word = many
    return f"{value} {word}"


def _percent(value: Decimal, *, places: int = 1) -> str:
    """Процент по-русски с запятой и знаком: «+11,1%», «−1,2%», «+0,0%» (P2-09).

    Знак «−» — типографский минус (U+2212), как в интерфейсе замены; Decimal
    округляется half-even до `places` знаков, лишние нули не печатаются.
    """
    quantized = value.quantize(Decimal(1).scaleb(-places))
    text = _number(abs(quantized), places)
    return f"+{text}%" if quantized >= 0 else f"−{text}%"


def _portions_text(value: Decimal | None) -> str:
    """Порции по-русски с единицей и запятой: «1,5 порции», «3 порции», «1 порция» (E2E-24)."""
    if value is None:
        return UNKNOWN
    if value % 1 == 0:
        return _plural(int(value), "порция", "порции", "порций")
    return f"{_number(value)} порции"


def _portions(entry: MenuEntry, names: dict[str, str]) -> list[str]:
    portions = {portion.member_id: portion for portion in entry.portions or []}
    return [
        (
            f"{name}: {_portions_text(portions[member_id].servings)}, "
            f"{_fmt_qty(portions[member_id].weight_g, 'g')}, "
            f"{_fmt_kcal(portions[member_id].nutrients.kcal)} ккал"
        ) if member_id in portions else f"{name}: порция неизвестна"
        for member_id, name in names.items()
    ]


def _tools(snapshot: RecipeSnapshot) -> str:
    ids = snapshot.recipe.tool_ids
    if ids is None:
        return "Инструменты: неизвестны"
    if not ids:
        return "Инструменты: не нужны (проверено)"
    return "Инструменты: " + ", ".join(
        snapshot.tools[tool_id].name if tool_id in snapshot.tools
        else f"название неизвестно ({tool_id})" for tool_id in ids
    )


def _price_details(observation: PriceObservation | None) -> str:
    if observation is None:
        return "Источник, дата, применимость карты и условия: неизвестны"
    valid = observation.valid_until.isoformat() if observation.valid_until else UNKNOWN
    card = "применима" if observation.loyalty_applicable else "не применима"
    return (
        f"Источник: {observation.source}; дата: {_date(observation.observed_at)}; "
        f"цена: {_fmt_rub(observation.price_kopecks)}; карта: {card}; "
        f"действует до: {valid}; условия: {observation.conditions or 'не указаны'}"
    )


def _slot_label(meal: str, meal_index: int) -> str:
    if meal == "perekus":
        return f"Перекус {meal_index + 1}"
    return MEAL_RU[meal]


def _report(menu: MenuDraft | MenuPlan) -> Report:
    """Готовит только представление сохранённых данных, не рассчитывает закупку."""
    is_plan = isinstance(menu, MenuPlan)
    request = menu.request_snapshot
    quote = menu.basket_quote if isinstance(menu, MenuPlan) else menu.quote
    prices = menu.price_snapshot
    requirements = shopping_list_for(menu)
    recipes = {snapshot.recipe.id: snapshot for snapshot in menu.recipe_snapshots}
    names = {member.id: member.label for member in request.members}
    ingredient_names = {
        ingredient_id: ingredient.name
        for snapshot in menu.recipe_snapshots
        for ingredient_id, ingredient in snapshot.ingredients.items()
    }

    def ingredient_name(ingredient_id: int) -> str:
        return ingredient_names.get(ingredient_id, f"Название неизвестно (ID {ingredient_id})")

    summary = [
        ("Период", f"{_date_only(request.start_date)} — {_date_only(request.end_date)}, "
                   f"{_plural(request.duration_days, 'день', 'дня', 'дней')}"),
        ("Версия меню", str(menu.revision) if isinstance(menu, MenuPlan) else "не присвоена"),
        ("Покупки к меню с", _date_only(request.start_date)),
    ]
    if quote is not None:
        summary.extend([
            ("Исходный бюджет", _fmt_rub(request.budget_kopecks)),
            ("Разрешённый резерв", f"{request.budget_overrun_pct}%"),
        ])
    if menu.provenance is not None and quote is not None:
        trace = menu.provenance
        summary.extend([
            ("Поиск до исходного бюджета", (
                "выполнялся" if trace.budget_search_attempted is True else
                "не выполнялся" if trace.budget_search_attempted is False else UNKNOWN
            )),
            ("Результат попытки до бюджета", {
                "not_attempted": "не выполнялась",
                "found": "найдено меню в пределах бюджета",
                "not_found": "в ограниченном поиске меню не найдено",
                "timed_out": "исчерпано время бюджетной фазы",
                "needs_data": "недостаточно данных для подтверждения стоимости",
            }.get(trace.budget_search_outcome or "", UNKNOWN)),
        ])
    if prices:
        store = prices.store_context
        summary.extend([
            ("Магазин", f"{store.chain}, {store.address}; канал: {store.channel}"),
            ("Дата снимка цен", _date(prices.as_of)),
            ("Карта лояльности", "включена" if prices.loyalty_card_enabled else "выключена"),
            ("Типы цен", "по карте / обычная / ручная — указаны по позициям"),
        ])
    if quote:
        summary.extend([
            ("Бюджет расчёта", _fmt_rub(quote.budget_kopecks)),
            ("Лимит с резервом", _fmt_rub(quote.limit_kopecks)),
            ("Размер резерва", _fmt_rub(quote.limit_kopecks - quote.budget_kopecks)),
            ("Сумма покупки", _fmt_rub(quote.total_kopecks)),
            ("Известная часть", _fmt_rub(quote.known_total_kopecks)),
            ("Фактическое превышение", (
                _fmt_rub(quote.overrun_kopecks) if quote.total_kopecks is not None else UNKNOWN
            )),
            ("Бюджетный статус", {
                "within_budget": "в пределах бюджета",
                "within_allowance": "использован разрешённый резерв",
                "over_limit": "лимит с резервом превышен",
                "unknown": UNKNOWN,
            }[quote.budget_status]),
        ])
        if quote.budget_status in {"within_allowance", "over_limit"}:
            summary.append(("Причина использования резерва", (
                menu.provenance.reserve_reason if menu.provenance else None
            ) or "не указана в снимке"))
    validation = menu.validation
    summary.append(("Проверка ограничений", (
        "выполнены" if validation.ok else "не выполнены"
    ) if validation is not None and is_plan else "черновик, не подтверждены"))
    notices: list[str] = []
    if validation:
        notices.extend(f"{issue.code}: {issue.message}" for issue in validation.issues)
    if isinstance(menu, MenuDraft):
        notices.extend(menu.issues)
    if quote and quote.home_confirmation_pending:
        notices.append("Есть неподтверждённые домашние продукты — сумма условная, принять меню нельзя.")
    elif requirements.home_confirmation_pending:
        notices.append("Есть неподтверждённые домашние продукты — подтвердите объёмы перед принятием меню.")

    # Сетка duration_days × slots_per_day
    slots = {(entry.day, entry.meal, entry.slot_index): entry for entry in menu.entries}
    grid = []
    for day in range(request.duration_days):
        cells = []
        for meal, slot_index in request.slot_specs():
            entry = slots.get((day, meal, slot_index))
            snapshot = recipes.get(entry.recipe_id) if entry and entry.recipe_id is not None else None
            if entry is None or snapshot is None:
                cells.append(("Приём пищи не заполнен", ["Порции и время: неизвестны"]))
            else:
                cells.append((snapshot.recipe.title_ru, [
                    *_portions(entry, names),
                    f"Время: {_time(entry.total_min)}; активно: {_time(entry.active_min)}",
                ]))
        grid.append(cells)

    # Дневные калории участников
    daily_rows = []
    for day in range(request.duration_days):
        values = []
        for member in request.members:
            total = Decimal(0)
            known = True
            for meal, slot_index in request.slot_specs():
                entry = slots.get((day, meal, slot_index))
                portion = next((
                    portion for portion in entry.portions or [] if portion.member_id == member.id
                ), None) if entry and entry.recipe_id is not None else None
                if portion is None:
                    known = False
                    break
                total += portion.nutrients.kcal
            if known:
                deviation = ((total - member.kcal_target) / member.kcal_target * 100).quantize(
                    Decimal("0.1")
                )
                values.append(f"{_fmt_kcal(total)} ккал ({_percent(deviation)})")
            else:
                values.append(UNKNOWN)
        daily_rows.append((request.day_label(day), *values))
    daily = Table("Калории участников по дням", (
        "День", *(f"{member.label}, цель {_fmt_kcal(member.kcal_target)} ккал" for member in request.members)
    ), daily_rows)

    # Карточки выбранных рецептов с фактическими масштабами
    used: dict[int, list[MenuEntry]] = {}
    for entry in menu.entries:
        if entry.recipe_id is not None:
            used.setdefault(entry.recipe_id, []).append(entry)
    cards = []
    for recipe_id, entries in used.items():
        snapshot = recipes.get(recipe_id)
        if snapshot is None:
            continue
        recipe = snapshot.recipe
        details = [
            _tools(snapshot),
            f"Время: {_time(recipe.metadata.total_min)}; активно: {_time(recipe.metadata.active_min)}",
            f"Базовый рецепт: {_portions_text(recipe.base_servings)}; "
            f"масса готовой стандартной порции: {_fmt_qty(recipe.portion_weight_g, 'g')}",
            f"КБЖУ на 100 г готового блюда: {_nutrients(recipe.nutrition.per_100g)}",
            f"КБЖУ на стандартную порцию: {_nutrients(recipe.nutrition.per_portion)}",
            f"Точность КБЖУ: {PRECISION[recipe.nutrition.precision]}; "
            f"источник КБЖУ: {recipe.nutrition.source_notes or 'не указан'}",
            f"Источник рецепта: {recipe.source.name}, {recipe.source.source_id}"
            + (f"; {recipe.source.url}" if recipe.source.url else ""),
        ]
        if recipe.description:
            details.insert(0, recipe.description)
        steps = recipe.steps
        if recipe.is_demo:
            details.insert(
                0,
                "Демонстрационное блюдо — не для приготовления. "
                "Рассчитайте новое меню из реальных рецептов.",
            )
            steps = []
        preparations = []
        for entry in entries:
            label = (
                f"{request.day_label(entry.day)}, "
                f"{request.slot_label(entry.meal, entry.slot_index)}; "
                f"масштаб {_number(entry.recipe_scale)}"
            )
            lines = [
                f"Приготовлено {_portions_text(entry.cooked_servings)}, "
                f"{_portions_text(entry.unused_servings)} не использовано",
                *_portions(entry, names),
                *(f"{ingredient_name(item.ingredient_id)} — {_fmt_qty(item.quantity, item.unit)}"
                  for item in entry.ingredients),
            ]
            if not entry.ingredients:
                lines.append("Количество ингредиентов: неизвестно")
            preparations.append((label, lines))
        # Короткие карточки держим целыми; длинные разрешаем делить между строками/шагами.
        content_size = sum(len(line) for line in details + steps) + sum(
            len(label) + sum(map(len, lines)) for label, lines in preparations
        )
        cards.append(RecipeCard(
            recipe.title_ru, details, preparations, steps,
            content_size > 2400 or len(steps) + len(preparations) > 12,
        ))

    # Покупки по отделам
    shopping = []
    if quote:
        observations = {
            observation.idempotency_key: observation for observation in prices.observations
        } if prices else {}
        for department in _department_order(item.department for item in quote.items):
            rows = []
            for item in quote.items:
                if item.department != department:
                    continue
                observation = observations.get(item.observation_id) if item.observation_id else None
                purchase = _purchase_text(item)
                product = item.product_snapshot
                if product:
                    if product.sale_kind == "pack":
                        purchase += f" по {_fmt_qty(product.pack_qty, product.unit)}"
                    else:
                        purchase += (
                            f"; база {_fmt_qty(product.price_basis_qty, product.unit)}; "
                            f"минимум {_fmt_qty(product.min_qty, product.unit)}; "
                            f"шаг {_fmt_qty(product.step_qty, product.unit)}"
                        )
                rows.append((
                    item.name, _fmt_qty(item.needed_qty, item.unit), purchase,
                    _fmt_qty(item.leftover_qty, item.unit), _fmt_rub(item.cost_kopecks),
                    f"{PRICE_KIND[item.price_kind]}; {_price_details(observation)}",
                ))
            if rows:
                shopping.append(Table(department_label(department, shop=True), (
                    "Продукт", "Нужно", "Купить", "Остаток", "Сумма", "Цена и условия",
                ), rows))
        unknown_rows = [
            (ingredient_name(ingredient_id), "нет применимой цены") for ingredient_id in quote.missing
        ] + [(ingredient_name(ingredient_id), "цена устарела") for ingredient_id in quote.stale]
        if unknown_rows:
            shopping.append(Table("Нужно уточнить", ("Продукт", "Причина"), unknown_rows))
    else:
        for department in _department_order(item.department for item in requirements.items):
            shopping.append(Table(department_label(department, shop=True), ("Продукт", "Нужно купить"), [
                (item.name, _fmt_qty(item.quantity, item.unit))
                for item in requirements.items if item.department == department
            ]))
    resources = quote if quote is not None else requirements
    if resources.home_items:
        shopping.append(Table("Есть дома", ("Продукт", "Нужно на период", "Подтверждение"), [
            (
                ingredient_name(item.ingredient_id), _fmt_qty(item.needed_qty, item.unit),
                {
                    "confirmed": "подтверждено",
                    "pending": "ожидает подтверждения",
                    "outdated": "устарело, требуется подтверждение",
                }[item.confirmation_status]
                + f"; подтверждённый объём: {_fmt_qty(item.confirmed_for_qty, item.unit)}",
            ) for item in resources.home_items
        ]))
    if resources.not_purchased:
        shopping.append(Table("Что не покупаем", ("Продукт", "Нужно", "Причина"), [
            (ingredient_name(item.ingredient_id), _fmt_qty(item.needed_qty, item.unit), item.reason)
            for item in resources.not_purchased
        ]))
    if requirements.unresolved:
        unresolved_reasons = menu_unresolved_reasons(menu)
        shopping.append(Table(
            "Нужно уточнить количество",
            ("Продукт", "Исходное количество", "Причина"),
            [
                (
                    ingredient_name(item.ingredient_id),
                    _fmt_qty(item.quantity, item.unit),
                    "не удалось перевести количество, проверьте единицы"
                    + (f": {unresolved_reasons[item.ingredient_id]}"
                       if item.ingredient_id in unresolved_reasons else ""),
                )
                for item in requirements.needs if item.ingredient_id in requirements.unresolved
            ],
        ))
    return Report(
        f"Меню на {_plural(request.duration_days, 'день', 'дня', 'дней')}: "
        f"{request.start_date} — {request.end_date}",
        not is_plan, summary, grid,
        [request.day_label(day) for day in range(request.duration_days)],
        [request.slot_label(meal, slot_index) for meal, slot_index in request.slot_specs],
        daily, cards, shopping, notices,
    )


def _env() -> Environment:
    return Environment(
        loader=PackageLoader("app.services.report", "templates"),
        autoescape=select_autoescape(["html"]),
    )


def render_html(menu: MenuDraft | MenuPlan) -> str:
    """HTML и PDF используют те же подготовленные значения, что текстовый отчёт."""
    request = menu.request_snapshot
    fonts = Path(__file__).resolve().parents[3] / "fonts"
    return _env().get_template("plan.html").render(
        report=_report(menu),
        meals=[request.slot_label(meal, slot_index) for meal, slot_index in request.slot_specs()],
        font_regular=(fonts / "DejaVuSans.ttf").as_uri(),
        font_bold=(fonts / "DejaVuSans-Bold.ttf").as_uri(),
    )


def render_text(menu: MenuDraft | MenuPlan) -> str:
    """Текстовый отчёт из того же снимка и форматирования, без живых данных."""
    report = _report(menu)
    request = menu.request_snapshot
    lines = [report.title]
    if report.draft:
        lines.append("Черновик, расчёт не подтверждён. Ограничения могут быть не выполнены.")
    lines.extend(f"{label}: {value}" for label, value in report.summary)
    lines.extend(report.notices)
    lines.append("\nСетка меню")
    for day, cells in zip(report.days, report.grid, strict=True):
        for (meal, slot_index), (title, details) in zip(
            request.slot_specs(), cells, strict=True
        ):
            lines.append(f"{day}, {request.slot_label(meal, slot_index)}: {title}")
            lines.extend(details)

    def table(value: Table) -> None:
        lines.append(f"\n{value.title}")
        lines.append(" | ".join(value.headers))
        lines.extend(" | ".join(row) for row in value.rows)

    table(report.daily)
    for card in report.cards:
        lines.append(f"\n{card.title}")
        lines.extend(card.details)
        for label, ingredients in card.preparations:
            lines.append(label)
            lines.extend(ingredients)
        lines.extend(f"{index}. {step}" for index, step in enumerate(card.steps, start=1))
        if not card.steps:
            lines.append("Шаги: неизвестны")
    for value in report.shopping:
        table(value)
    return "\n".join(lines) + "\n"


def snapshot_checksum(menu: MenuDraft | MenuPlan) -> str:
    """Ключ актуальности PDF: версия формата + хэш JSON снимка (P1-09).

    Версия формата меняется вместе с рендером, чтобы старый кэш PDF
    (например, с прежними количествами/отделами) не отдавался после правки.
    """
    payload = f"pdf-format:{PDF_FORMAT_VERSION}|" + menu.model_dump_json()
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def shopping_checksum(menu: MenuPlan, checks: dict[int, bool] | None = None) -> str:
    """Ключ актуальности PDF списка покупок: снимок + отметки «куплено».

    Отметки влияют только на колонку «Куплено», поэтому в кэш-файле учитываются
    как часть имени: отметили продукт — PDF перегенерируется (P1-09).
    """
    marks = sorted({int(key): bool(value) for key, value in (checks or {}).items()}.items())
    material = snapshot_checksum(menu) + "|" + json.dumps(marks)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def menu_cache_name(menu: MenuDraft | MenuPlan) -> str:
    """Имя файла кэша меню: ревизия (для принятого) и хэш снимка (P1-09).

    Хэш `snapshot_json` в имени — самый простой признак актуальности: поменялся
    снимок (ревизия, порции, цены) — поменялось имя, старый файл не отдаётся.
    """
    revision = menu.revision if isinstance(menu, MenuPlan) else 0
    return f"week-{menu.request_snapshot.week_key}-r{revision}-{snapshot_checksum(menu)}.pdf"


def shopping_cache_name(menu: MenuPlan, checks: dict[int, bool] | None = None) -> str:
    """Имя файла кэша списка покупок: ревизия, хэш снимка и хэш отметок «куплено»."""
    return (
        f"week-{menu.week_key}-r{menu.revision}-shopping-"
        f"{shopping_checksum(menu, checks)}.pdf"
    )


def _human_filename(stem: str, menu: MenuDraft | MenuPlan, *, revision_note: bool = False) -> str:
    """Читаемое имя файла для скачивания: «Меню на неделю 18.12.2026.pdf» (P1-09).

    Внутреннее имя кэша остаётся латиницей (`week-…-rN-<hash>.pdf`), а
    `Content-Disposition` получает русское имя; для архивной ревизии — «ревизия N».
    """
    request = menu.request_snapshot
    period = "неделю" if request.duration_days == 7 else f"{request.duration_days} день"
    name = f"{stem} на {period} {_date_only(request.start_date)}"
    revision = menu.revision if isinstance(menu, MenuPlan) else 0
    if revision_note or revision > 1:
        name += f" (ревизия {revision})"
    return name + ".pdf"


def download_name(menu: MenuDraft | MenuPlan, *, revision_note: bool = False) -> str:
    """Имя меню для `Content-Disposition` (RFC 5987 `filename*` формирует Starlette)."""
    return _human_filename("Меню", menu, revision_note=revision_note)


def shopping_download_name(menu: MenuPlan) -> str:
    """Имя списка покупок для `Content-Disposition`."""
    return _human_filename("Список покупок", menu)


def render_pdf(menu: MenuDraft | MenuPlan, path: Path) -> Path:
    """Рендерит A4 PDF из снимка. Кириллица — DejaVu Sans (fonts/)."""
    setup_native_libs(load_settings())
    from weasyprint import HTML

    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("report: рендер %s (%s)", path, menu.kind)
    HTML(string=render_html(menu)).write_pdf(path, pdf_tags=True)
    log.info("report: готов %s (%d байт)", path, path.stat().st_size)
    return path


@dataclass(frozen=True)
class ShoppingSection:
    title: str
    headers: tuple[str, ...]
    rows: Sequence[tuple[str, ...]]


@dataclass(frozen=True)
class ShoppingReport:
    title: str
    summary: list[tuple[str, str]]
    subtotal: list[tuple[str, str]]
    sections: list[ShoppingSection]
    notices: list[str]


def _shopping_report(menu: MenuPlan, checks: dict[int, bool]) -> ShoppingReport:
    """Список покупок: только позиции закупки, без меню и без названий блюд (E2E-12).

    Количества и подписи отделов совпадают с веб-витриной (`shop_quantity`,
    `department_label(..., shop=True)`, единый порядок отделов), дата — начало
    меню («Покупки к меню с …»), в колонке «Куплено» — квадратик для печати.
    """
    request = menu.request_snapshot
    quote = menu.basket_quote
    requirements = shopping_list_for(menu)
    ingredients = {
        ingredient_id: ingredient
        for snapshot in menu.recipe_snapshots
        for ingredient_id, ingredient in snapshot.ingredients.items()
    }
    ingredient_names = {
        ingredient_id: ingredient.name for ingredient_id, ingredient in ingredients.items()
    }

    def ingredient_name(ingredient_id: int) -> str:
        return ingredient_names.get(ingredient_id, f"Название неизвестно (ID {ingredient_id})")

    def shop_qty(value: Decimal | None, unit: str, ingredient_id: int) -> str:
        return shop_quantity(value, unit, ingredients.get(ingredient_id))

    def bought_mark(ingredient_id: int) -> str:
        return CHECKED_BOX if checks.get(ingredient_id, False) else CHECKBOX

    summary = [
        ("Период", f"{_date_only(request.start_date)} — {_date_only(request.end_date)}, "
                   f"{_plural(request.duration_days, 'день', 'дня', 'дней')}"),
        ("Покупки к меню с", _date_only(request.start_date)),
        ("Версия меню", str(menu.revision)),
    ]
    subtotal: list[tuple[str, str]] = []
    if quote is not None:
        if menu.price_snapshot is not None:
            store = menu.price_snapshot.store_context
            summary.append(("Магазин", f"{store.chain}, {store.address}; канал: {store.channel}"))
        subtotal.extend([
            ("Итого", _fmt_rub(quote.total_kopecks)),
            ("Бюджет периода", _fmt_rub(quote.budget_kopecks)),
            ("Лимит с резервом", _fmt_rub(quote.limit_kopecks)),
        ])
    notices: list[str] = []

    sections: list[ShoppingSection] = []
    if quote is not None:
        for department in _department_order(item.department for item in quote.items):
            rows: list[tuple[str, ...]] = []
            for item in quote.items:
                if item.department != department:
                    continue
                rows.append((
                    item.name,
                    _shop_purchase_text(item, ingredients.get(item.ingredient_id)),
                    shop_qty(item.leftover_qty, item.unit, item.ingredient_id),
                    _fmt_rub(item.cost_kopecks),
                    bought_mark(item.ingredient_id),
                ))
            if rows:
                sections.append(ShoppingSection(department_label(department, shop=True), (
                    "Продукт", "Купить", "Остаток", "Сумма", "Куплено",
                ), rows))
        if quote.missing or quote.stale:
            unknown_rows: list[tuple[str, ...]] = [
                (ingredient_name(item), "нет применимой цены") for item in quote.missing
            ]
            unknown_rows += [(ingredient_name(item), "цена устарела") for item in quote.stale]
            sections.append(ShoppingSection("Нужно уточнить", ("Продукт", "Причина"), unknown_rows))
    else:
        for department in _department_order(item.department for item in requirements.items):
            need_rows: list[tuple[str, ...]] = [
                (
                    item.name,
                    shop_qty(item.quantity, item.unit, item.ingredient_id),
                    bought_mark(item.ingredient_id),
                )
                for item in requirements.items if item.department == department
            ]
            if need_rows:
                sections.append(ShoppingSection(
                    department_label(department, shop=True),
                    ("Продукт", "Купить", "Куплено"),
                    need_rows,
                ))

    resources = quote if quote is not None else requirements
    if resources.home_items:
        sections.append(ShoppingSection("Есть дома", ("Продукт", "Нужно на период"), [
            (
                ingredient_name(item.ingredient_id),
                shop_qty(item.needed_qty, item.unit, item.ingredient_id),
            )
            for item in resources.home_items
        ]))
    if resources.not_purchased:
        sections.append(ShoppingSection("Не нужно покупать", ("Продукт", "Нужно", "Причина"), [
            (
                ingredient_name(item.ingredient_id),
                shop_qty(item.needed_qty, item.unit, item.ingredient_id),
                item.reason,
            )
            for item in resources.not_purchased
        ]))
    if requirements.unresolved:
        unresolved_reasons = menu_unresolved_reasons(menu)
        sections.append(ShoppingSection("Нужно уточнить количество", (
            "Продукт", "Исходное количество", "Причина",
        ), [
            (
                ingredient_name(item.ingredient_id),
                _fmt_qty(item.quantity, item.unit),
                "не удалось перевести количество, проверьте единицы"
                + (f": {unresolved_reasons[item.ingredient_id]}"
                   if item.ingredient_id in unresolved_reasons else ""),
            )
            for item in requirements.needs if item.ingredient_id in requirements.unresolved
        ]))
    return ShoppingReport("Список покупок", summary, subtotal, sections, notices)


def render_shopping_html(menu: MenuPlan, checks: dict[int, bool]) -> str:
    """HTML списка покупок для PDF: сводка, позиции по отделам, отметки «куплено»."""
    fonts = Path(__file__).resolve().parents[3] / "fonts"
    return _env().get_template("shopping.html").render(
        report=_shopping_report(menu, checks),
        font_regular=(fonts / "DejaVuSans.ttf").as_uri(),
        font_bold=(fonts / "DejaVuSans-Bold.ttf").as_uri(),
    )


def render_shopping_pdf(menu: MenuPlan, path: Path, checks: dict[int, bool] | None = None) -> Path:
    """Отдельный PDF списка покупок (E2E-12): без сетки меню и карточек рецептов."""
    setup_native_libs(load_settings())
    from weasyprint import HTML

    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("report: рендер списка покупок %s (ревизия %s)", path, menu.revision)
    HTML(string=render_shopping_html(menu, checks or {})).write_pdf(path, pdf_tags=True)
    log.info("report: список покупок готов %s (%d байт)", path, path.stat().st_size)
    return path
