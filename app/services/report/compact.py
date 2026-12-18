"""Компактные печатные форматы меню (P2-05): «на холодильник», список покупок, CSV.

Модуль дополняет `renderer.py` и не меняет его поведение:

* `render_compact_html` / `render_compact_pdf` — сетка «день × приём» только
  с названиями блюд и порциями: без шагов, карточек, версии и бюджета.
  Для недели сетка альбомная (A4 landscape), для 31 дня — книжная A4,
  чтобы таблица не сплющилась.
* `render_shopping_print_html` / `render_shopping_print_pdf` — список покупок
  для печати: вместо «да/нет» пустой квадратик `☐`; `blank=True` — пустой
  бланк для распечатки (без отметок, сумм и сводки).
* `shopping_csv` — CSV списка покупок (UTF-8 с BOM, `;`-разделитель) для Excel.

Вход — только снимок `MenuPlan`, как и в `renderer.py`: живые каталог и цены
не читаются. Шрифты — локальные `fonts/DejaVuSans*.ttf` (кириллица и `☐`).
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from io import StringIO
from pathlib import Path
from urllib.parse import quote

from jinja2 import Environment, PackageLoader, select_autoescape

from app.config import load_settings, setup_native_libs
from app.log import get_logger
from app.services.contracts import MenuDraft, MenuEntry, MenuPlan, QuoteItem, ShoppingItem
from app.services.report.renderer import _DEPARTMENT_NAMES, _number, _shopping_report
from app.services.shopping.requirements import shopping_list_for
from app.text import days_word

log = get_logger(__name__)

CHECKBOX = "☐"
CSV_BOM = "\ufeff"
CSV_COLUMNS = ("Отдел", "Продукт", "Количество", "Единица", "Куплено")
CSV_UNIT_LABELS = {"g": "г", "ml": "мл", "pcs": "шт."}
# Неделя помещается на альбомный лист; длинный период — книжный, чтобы
# колонки приёмов не превращались в узкие полоски.
COMPACT_LANDSCAPE_MAX_DAYS = 7
COMPACT_FONT_PT = 11
COMPACT_DENSE_FONT_PT = 10


@dataclass(frozen=True)
class CompactCell:
    """Ячейка сетки: название блюда и короткие порции по участникам."""

    title: str
    portions: tuple[str, ...]


@dataclass(frozen=True)
class CompactRow:
    day: str
    cells: tuple[CompactCell, ...]


@dataclass(frozen=True)
class CompactReport:
    """Представление для шаблона `plan_compact.html` (без версии и бюджета)."""

    title: str
    period: str
    meals: tuple[str, ...]
    rows: tuple[CompactRow, ...]
    page_size: str
    font_pt: int
    draft: bool


def _env() -> Environment:
    return Environment(
        loader=PackageLoader("app.services.report", "templates"),
        autoescape=select_autoescape(["html"]),
    )


def _fonts() -> tuple[str, str]:
    fonts = Path(__file__).resolve().parents[3] / "fonts"
    return (fonts / "DejaVuSans.ttf").as_uri(), (fonts / "DejaVuSans-Bold.ttf").as_uri()


def _short_portions(entry: MenuEntry | None, names: dict[str, str]) -> tuple[str, ...]:
    """Порции по участникам коротко: «Аня — 1,5 порц.», «Борис — 2 порц.»."""
    if entry is None or entry.recipe_id is None or not entry.portions:
        return ()
    portions = {portion.member_id: portion for portion in entry.portions}
    lines: list[str] = []
    for member_id, name in names.items():
        portion = portions.get(member_id)
        if portion is None:
            continue
        lines.append(f"{name} — {_portions(portion.servings)}")
    return tuple(lines)


def _portions(value: Decimal) -> str:
    """Коротко «2 порц.» / «1,5 порц.»; «порция» не склоняем, чтобы не пухла ячейка."""
    amount = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    text = f"{amount:f}".rstrip("0").rstrip(".")
    return f"{text.replace('.', ',')} порц."


def _compact_report(
    menu: MenuDraft | MenuPlan, *, landscape: bool | None = None,
) -> CompactReport:
    request = menu.request_snapshot
    names = {member.id: member.label for member in request.members}
    recipes = {snapshot.recipe.id: snapshot for snapshot in menu.recipe_snapshots}
    slots = {(entry.day, entry.meal, entry.slot_index): entry for entry in menu.entries}
    specs = request.slot_specs()
    rows: list[CompactRow] = []
    for day in range(request.duration_days):
        cells: list[CompactCell] = []
        for meal, slot_index in specs:
            entry = slots.get((day, meal, slot_index))
            snapshot = recipes.get(entry.recipe_id) if entry and entry.recipe_id is not None else None
            if entry is None or snapshot is None:
                cells.append(CompactCell("Приём пищи не заполнен", ()))
            else:
                cells.append(CompactCell(snapshot.recipe.title_ru, _short_portions(entry, names)))
        rows.append(CompactRow(request.day_label(day), tuple(cells)))
    if landscape is None:
        # Неделя — альбомный лист; 31 день — книжный, чтобы не сплющить колонки.
        landscape = request.duration_days <= COMPACT_LANDSCAPE_MAX_DAYS
    dense = request.snacks_per_day > 1 or request.meals_per_day > 3 or len(specs) > 4
    font_pt = COMPACT_DENSE_FONT_PT if dense else COMPACT_FONT_PT
    return CompactReport(
        title="Меню на холодильник",
        period=f"{request.start_date:%d.%m.%Y} — {request.end_date:%d.%m.%Y}, "
               f"{days_word(request.duration_days)}",
        meals=tuple(request.slot_label(meal, index) for meal, index in specs),
        rows=tuple(rows),
        page_size="A4 landscape" if landscape else "A4 portrait",
        font_pt=font_pt,
        draft=not isinstance(menu, MenuPlan) or menu.validation is None,
    )


def render_compact_html(menu: MenuDraft | MenuPlan, *, landscape: bool | None = None) -> str:
    """HTML компактного меню «на холодильник»: только названия блюд и порции.

    `landscape=True/False` — принудительная ориентация; `None` — по периоду.
    """
    font_regular, font_bold = _fonts()
    return _env().get_template("plan_compact.html").render(
        report=_compact_report(menu, landscape=landscape),
        font_regular=font_regular,
        font_bold=font_bold,
    )


def render_compact_pdf(
    menu: MenuDraft | MenuPlan, path: Path, *, landscape: bool | None = None,
) -> Path:
    """PDF компактного меню «на холодильник» (P2-05); шрифты — локальный DejaVu Sans."""
    setup_native_libs(load_settings())
    from weasyprint import HTML

    path.parent.mkdir(parents=True, exist_ok=True)
    revision = menu.revision if isinstance(menu, MenuPlan) else "черновик"
    log.info("report: компактный рендер %s (ревизия %s)", path, revision)
    HTML(string=render_compact_html(menu, landscape=landscape)).write_pdf(path)
    log.info("report: компактный рендер готов %s (%d байт)", path, path.stat().st_size)
    return path


# ------------------------------------------------------------------ список покупок


def _department_label(department: str) -> str:
    """Подпись отдела как в `renderer.py`: «Бакалея», «Молочные продукты»."""
    cleaned = department.strip() or "прочее"
    return _DEPARTMENT_NAMES.get(cleaned.casefold(), cleaned[:1].upper() + cleaned[1:])


def _print_sections(
    menu: MenuPlan, checks: dict[int, bool], *, blank: bool,
) -> list[tuple[str, tuple[str, ...], list[tuple[str, ...]]]]:
    """Секции списка покупок с квадратиком в колонке «Куплено».

    В `renderer._shopping_report` вместо квадратика стоят «да/нет»; здесь
    заменяем их на `☐` (пустой квадратик для печати) или `☑`, если позиция
    уже отмечена в цифровой выгрузке. `blank=True` — всегда `☐` и без сумм.
    """
    report = _shopping_report(menu, checks)
    sections: list[tuple[str, tuple[str, ...], list[tuple[str, ...]]]] = []
    for section in report.sections:
        headers = list(section.headers)
        bought_index = headers.index("Куплено") if "Куплено" in headers else None
        sum_index = headers.index("Сумма") if "Сумма" in headers else None
        if blank and sum_index is not None:
            # В пустом бланке суммы не печатаем — колонка остаётся под пометки.
            headers[sum_index] = "Отметка"
        rows: list[tuple[str, ...]] = []
        for row in section.rows:
            values = list(row)
            if bought_index is not None:
                values[bought_index] = CHECKBOX
            if blank and sum_index is not None:
                values[sum_index] = ""
            rows.append(tuple(values))
        sections.append((section.title, tuple(headers), rows))
    return sections


def render_shopping_print_html(
    menu: MenuPlan, checks: dict[int, bool] | None = None, *, blank: bool = False,
) -> str:
    """HTML списка покупок для печати: пустой квадратик `☐` в колонке «Куплено».

    `blank=True` — пустой бланк для распечатки: без отметок, сумм и сводки.
    """
    active_checks = {} if blank else (checks or {})
    report = _shopping_report(menu, active_checks)
    sections = _print_sections(menu, active_checks, blank=blank)
    summary = [] if blank else report.summary
    subtotal = [] if blank else report.subtotal
    font_regular, font_bold = _fonts()
    return _env().get_template("shopping_print.html").render(
        title="Список покупок (пустой бланк)" if blank else "Список покупок",
        period=report.summary[0][1] if report.summary else "",
        summary=summary,
        subtotal=subtotal,
        sections=sections,
        blank=blank,
        font_regular=font_regular,
        font_bold=font_bold,
    )


def render_shopping_print_pdf(
    menu: MenuPlan, path: Path, checks: dict[int, bool] | None = None, *, blank: bool = False,
) -> Path:
    """PDF списка покупок для печати (квадратик `☐`) или пустой бланк (`blank=True`)."""
    setup_native_libs(load_settings())
    from weasyprint import HTML

    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("report: печать списка покупок %s (ревизия %s, бланк=%s)", path, menu.revision, blank)
    HTML(string=render_shopping_print_html(menu, checks, blank=blank)).write_pdf(path)
    log.info("report: печать списка покупок готова %s (%d байт)", path, path.stat().st_size)
    return path


# ------------------------------------------------------------------ CSV


def _csv_number(value: Decimal) -> str:
    """Количество для CSV: до сотых, без хвостов Decimal, запятая по-русски."""
    return _number(value, 2)


def _csv_rows(menu: MenuPlan) -> list[tuple[str, str, str, str, str]]:
    """Строки CSV: отдел, продукт, количество, единица, куплено.

    Для котировки — покупное количество (`purchase_qty`), без котировки —
    потребность из списка покупок. Колонка «Куплено» остаётся пустой:
    это бланк для отметок.
    """
    quote = menu.basket_quote
    if quote is not None:
        items: list[QuoteItem | ShoppingItem] = list(quote.items)
    else:
        items = list(shopping_list_for(menu).items)
    rows: list[tuple[str, str, str, str, str]] = []
    for item in sorted(items, key=lambda entry: (entry.department, entry.name)):
        quantity = item.purchase_qty if isinstance(item, QuoteItem) else item.quantity
        unit = CSV_UNIT_LABELS.get(item.unit, item.unit)
        rows.append(
            (_department_label(item.department), item.name, _csv_number(quantity), unit, ""),
        )
    return rows


def shopping_csv(menu: MenuPlan) -> bytes:
    """CSV списка покупок: UTF-8 с BOM, `;`-разделитель, заголовок на русском."""
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    writer.writerows(_csv_rows(menu))
    return (CSV_BOM + buffer.getvalue()).encode("utf-8")


def shopping_csv_filename(plan: MenuPlan) -> str:
    """Имя файла выгрузки: `week-<KEY>-r<REV>-shopping.csv` (латиница и цифры)."""
    return f"week-{plan.week_key}-r{plan.revision}-shopping.csv"


def content_disposition(filename: str) -> str:
    """`Content-Disposition` с ASCII-запасным именем и RFC 5987 для кириллицы."""
    fallback = "".join(
        ch if ch.isascii() and (ch.isalnum() or ch in "-_.~") else "_" for ch in filename
    ) or "download.csv"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename)}"
