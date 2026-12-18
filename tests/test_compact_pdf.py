"""P2-05: компактный PDF «на холодильник», печать списка покупок, пустой бланк, CSV.

Модуль `app/services/report/compact.py` и роутер `app/web/routes/exports.py`
проверяются офлайн: PDF-рендер — через локальный WeasyPrint (Pango из `gtk/`),
веб-слой — на отдельном экземпляре `FastAPI` с временной SQLite и миграциями
Alembic (как `tests/test_today.py`): подключение роутера в `app/main.py`
делает интегратор, тест от него не зависит.
"""
from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import DEFAULTS, Settings
from app.db.models import PlanRow, WeekRequestRow
from app.db.session import make_engine, make_session_factory, session_scope
from app.errors import NotFoundUserError, UserError
from app.services.contracts import MenuDraft, MenuPlan, MenuRequest
from app.services.report.compact import (
    CSV_COLUMNS,
    content_disposition,
    render_compact_html,
    render_compact_pdf,
    render_shopping_print_html,
    render_shopping_print_pdf,
    shopping_csv,
    shopping_csv_filename,
)
from app.web.routes.exports import router as exports_router
from app.web.security import LocalOnlyMiddleware
from app.web.session import SessionMiddleware
from tests.factories import make_plan, make_request
from tests.test_report import _make_plan


def _pdf_document(path: Path) -> Any:
    return pymupdf.open(path)  # type: ignore[no-untyped-call]


def _pdf_text(path: Path) -> str:
    with _pdf_document(path) as document:
        return re.sub(r"\s+", " ", " ".join(page.get_text() for page in document)).strip()


def _compact_text(path: Path) -> str:
    """Текст PDF без переносов внутри дат: узкие колонки рвут «01.12.2026» на части."""
    raw = _pdf_text(path)
    return re.sub(r"(?<=\d)\s+(?=\d)", "", raw)


# ------------------------------------------------------------------ юнит-тесты рендера


def test_compact_html_shows_only_dish_names_and_portions() -> None:
    plan = _make_plan()
    html = render_compact_html(plan)
    assert "Меню на холодильник" in html
    assert "07.12.2026 — 13.12.2026" in html and "7 дней" in html
    assert "Каша овсяная" in html
    assert "Аня — 2 порц." in html and "Борис — 3 порц." in html
    assert "1,5 порц." in html
    # Технические поля и карточки рецептов в компактный лист не попадают.
    for hidden in ("Версия меню", "Сумма покупки", "499.95", "₽", "Бюджет", "КБЖУ",
                   "Шаги", "Инструменты", "Источник рецепта", "Этап"):
        assert hidden not in html, hidden
    assert "size: A4 landscape" in html


def test_compact_html_handles_empty_slots_and_draft_banner() -> None:
    plan = make_plan(make_request(budget_kopecks=700000))
    entries = [
        entry for entry in plan.entries if not (entry.day == 1 and entry.meal == "obed")
    ]
    draft = MenuDraft(
        request_snapshot=plan.request_snapshot, entries=entries,
        recipe_snapshots=plan.recipe_snapshots,
    )
    html = render_compact_html(draft)
    assert "Приём пищи не заполнен" in html
    assert "Черновик, расчёт не подтверждён." in html
    assert "Черновик" not in render_compact_html(plan)


def test_compact_pdf_is_one_landscape_page_for_week(tmp_path: Path) -> None:
    plan = make_plan(make_request(budget_kopecks=700000))
    target = render_compact_pdf(plan, tmp_path / "compact.pdf")
    assert target.exists() and target.stat().st_size > 1000
    with _pdf_document(target) as document:
        assert document.page_count == 1
        page = document[0]
        assert page.rect.width > page.rect.height  # альбомный A4
        text = page.get_text()
    assert "Меню на холодильник" in text
    assert "Каша овсяная" in text
    assert "Аня — 1,5 порц." in text
    assert "Версия меню" not in text and "₽" not in text


def test_compact_pdf_month_is_portrait_and_keeps_all_days(tmp_path: Path) -> None:
    base = make_plan(make_request(budget_kopecks=700000))
    request = MenuRequest.model_validate({
        **base.request_snapshot.model_dump(),
        "week_key": "2026-12-01-P31", "start_date": date(2026, 12, 1),
        "duration_days": 31, "shopping_date": date(2026, 11, 30),
    })
    entries = [
        entry.model_copy(update={"day": entry.day + week * 7})
        for week in range(5) for entry in base.entries if entry.day + week * 7 < 31
    ]
    plan = base.model_copy(update={
        "week_key": request.week_key, "request_snapshot": request, "entries": entries,
    })
    target = render_compact_pdf(plan, tmp_path / "month.pdf")
    with _pdf_document(target) as document:
        assert document.page_count >= 1
        assert document[0].rect.width < document[0].rect.height  # книжный A4 для 31 дня
    text = _compact_text(target)
    assert "31 день" in text
    assert "01.12.2026" in text and "28.12.2026" in text


def test_compact_html_forced_landscape_for_month() -> None:
    plan = _make_plan()
    plan.request_snapshot = MenuRequest.model_validate({
        **plan.request_snapshot.model_dump(),
        "week_key": "2026-12-01-P31", "start_date": date(2026, 12, 1),
        "duration_days": 31, "shopping_date": date(2026, 11, 30),
    })
    plan.entries = [
        entry.model_copy(update={"day": entry.day % 7 + week * 7})
        for week in range(5) for entry in plan.entries if entry.day % 7 + week * 7 < 31
    ]
    assert "size: A4 portrait" in render_compact_html(plan)
    assert "size: A4 landscape" in render_compact_html(plan, landscape=True)
    assert "size: A4 portrait" in render_compact_html(plan, landscape=False)


def test_compact_html_escapes_recipe_title() -> None:
    plan = _make_plan()
    plan.recipe_snapshots[0].recipe.title_ru = "<script>alert(1)</script>"
    html = render_compact_html(plan)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_shopping_print_html_uses_empty_checkbox_instead_of_yes_no() -> None:
    plan = _make_plan()
    html = render_shopping_print_html(plan, checks={})
    assert "☐" in html
    assert ">да<" not in html and ">нет<" not in html
    assert "Овсянка 900г" in html
    assert "Куплено" in html
    # P1-03: печатный список использует те же отделы, дату и количества, что витрина.
    assert "Крупы и бакалея" in html
    assert ">Бакалея<" not in html
    assert "Покупки к меню с" in html and "07.12.2026" in html
    assert "06.12.2026" not in html
    assert "4\u00a0500\u00a0г" in html


def test_shopping_print_quantities_are_rounded_like_web() -> None:
    """P1-03: в печатном списке нет дробных штук и «хвостов» Decimal."""
    plan = make_plan(make_request(budget_kopecks=700000))
    assert plan.basket_quote is not None
    item = plan.basket_quote.items[0]
    item.unit = "pcs"
    item.needed_qty = Decimal("9.1")
    item.purchase_qty = Decimal("9.75")
    item.leftover_qty = Decimal("0.69")
    item.sale_kind = "weighed"
    html = render_shopping_print_html(plan, checks={})
    assert "10\u00a0шт." in html
    assert "1\u00a0шт." in html
    assert "9,75" not in html and "0,69" not in html and "9,1" not in html


def test_shopping_print_shows_checked_box_and_blank_clears_it() -> None:
    """P1-03: отмеченное — ☑; пустой бланк `blank=1` всегда с ☐ и без сумм."""
    plan = _make_plan()
    checked = render_shopping_print_html(plan, checks={1: True})
    assert "☑" in checked
    blank = render_shopping_print_html(plan, checks={1: True}, blank=True)
    assert "☐" in blank and "☑" not in blank
    assert "499.95" not in blank and "Сумма" not in blank


def test_shopping_print_blank_has_no_sums_and_checkbox_only() -> None:
    plan = _make_plan()
    html = render_shopping_print_html(plan, checks={1: True}, blank=True)
    assert "☐" in html
    assert "499.95" not in html and "₽" not in html
    assert "Итого" not in html and "Бюджет" not in html
    assert "Сумма" not in html and "Отметка" in html
    assert "пустой бланк" in html
    assert "Куплено" in html and "Овсянка 900г" in html
    assert "Версия меню" not in html


def test_shopping_print_pdf_and_blank(tmp_path: Path) -> None:
    plan = _make_plan()
    printed = _pdf_text(render_shopping_print_pdf(plan, tmp_path / "print.pdf", checks={}))
    assert "☐" in printed and "Овсянка 900г" in printed
    assert "Крупы и бакалея" in printed and "Покупки к меню с 07.12.2026" in printed
    bought_column = printed.split("Куплено", 1)[1].split("Овсянка", 1)[0]
    assert "да" not in bought_column and "нет" not in bought_column
    blank = _pdf_text(render_shopping_print_pdf(plan, tmp_path / "blank.pdf", checks={}, blank=True))
    assert "☐" in blank and "499.95" not in blank and "₽" not in blank
    assert "пустой бланк" in blank.lower()
    assert "Покупки к меню с" not in blank


def test_shopping_csv_columns_bom_and_cyrillic() -> None:
    plan = _make_plan()
    raw = shopping_csv(plan)
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text), delimiter=";"))
    assert tuple(rows[0]) == CSV_COLUMNS
    assert rows[1] == ["Бакалея", "Овсянка 900г", "4500", "г", ""]
    assert "Овсянка" in text
    assert shopping_csv_filename(plan) == "week-2026-W50-r3-shopping.csv"
    assert content_disposition("week-2026-W50-r3-shopping.csv") == (
        'attachment; filename="week-2026-W50-r3-shopping.csv"; '
        "filename*=UTF-8''week-2026-W50-r3-shopping.csv"
    )


def test_shopping_csv_without_quote_uses_shopping_list() -> None:
    plan = make_plan(make_request(budget_kopecks=700000))
    plan.basket_quote = None
    rows = list(csv.reader(io.StringIO(shopping_csv(plan).decode("utf-8-sig")), delimiter=";"))
    assert rows[0] == list(CSV_COLUMNS)
    assert rows[1] == ["Бакалея", "Овсянка", "3150", "г", ""]


# ------------------------------------------------------------------ веб-слой


@pytest.fixture()
def alembic_factory(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    db_path = tmp_path / "compact.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    cfg.attributes["backup_dir"] = tmp_path / "backups"
    command.upgrade(cfg, "head")
    engine = make_engine(db_path)
    yield make_session_factory(engine)
    engine.dispose()


def _plan_fixture() -> MenuPlan:
    """План `make_plan` (ревизия 1) с бюджетом 700000 копеек и котировкой."""
    return make_plan(make_request(budget_kopecks=700000))


def _store_plan(
    factory: sessionmaker[Session], plan: MenuPlan | MenuDraft, *, state: str = "accepted",
    is_active: int = 1, revision: int = 1,
) -> int:
    with session_scope(factory) as session:
        row = PlanRow(
            week_request_id=1, request_version=1, revision=revision, state=state,
            is_active=is_active, snapshot_json=plan.model_dump_json(),
            created_at="2026-12-01T00:00:00+00:00",
        )
        session.add(row)
        session.flush()
        return row.id


def _seed_week_request(factory: sessionmaker[Session]) -> None:
    with session_scope(factory) as session:
        session.add(WeekRequestRow(
            week_key="2026-W50", version=1, updated_at="2026-12-01T00:00:00+00:00",
            document_json="{}",
        ))


def _client(factory: sessionmaker[Session], tmp_path: Path) -> TestClient:
    settings = Settings(values={
        **DEFAULTS, "db_path": str(tmp_path / "compact.db"),
        "backup_dir": str(tmp_path / "backups"), "log_dir": str(tmp_path / "logs"),
        "out_dir": str(tmp_path / "out"), "raw_dir": str(tmp_path / "raw"),
        "imports_dir": str(tmp_path / "imports"), "seed_dir": str(tmp_path / "seed"),
        "source_checks_dir": str(tmp_path / "checks"),
    })
    application = FastAPI()
    application.state.session_factory = factory
    application.state.settings = settings
    application.add_middleware(LocalOnlyMiddleware)
    application.add_middleware(SessionMiddleware)
    application.include_router(exports_router)

    # Ядро `app/main.py` мапит доменные ошибки в 404/409; здесь — то же для теста.
    @application.exception_handler(StarletteHTTPException)
    async def http_error(_request: object, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    @application.exception_handler(UserError)
    async def user_error(_request: object, exc: UserError) -> JSONResponse:
        return JSONResponse({"message": exc.user_message}, status_code=exc.status_code)

    return TestClient(application, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


@pytest.fixture()
def runner(tmp_path: Path, alembic_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    _seed_week_request(alembic_factory)
    with _client(alembic_factory, tmp_path) as http:
        yield http


def test_web_compact_pdf_route(
    runner: TestClient, alembic_factory: sessionmaker[Session], tmp_path: Path,
) -> None:
    plan_id = _store_plan(alembic_factory, _plan_fixture())
    response = runner.get(f"/pdf/compact?id={plan_id}")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-")
    assert 'filename="week-2026-W50-r1-compact.pdf"' in response.headers["content-disposition"]
    target = tmp_path / "out" / "week-2026-W50-r1-compact.pdf"
    assert target.exists()
    with _pdf_document(target) as document:
        assert document.page_count == 1
        assert document[0].rect.width > document[0].rect.height
    by_week = runner.get("/pdf/compact?week=2026-W50")
    assert by_week.status_code == 200 and by_week.content.startswith(b"%PDF-")
    landscape = runner.get(f"/pdf/compact?id={plan_id}&format=landscape")
    assert landscape.status_code == 200
    assert (tmp_path / "out" / "week-2026-W50-r1-landscape.pdf").exists()


def test_web_compact_format_landscape_forces_landscape_on_month(
    runner: TestClient, alembic_factory: sessionmaker[Session], tmp_path: Path,
) -> None:
    base = _plan_fixture()
    request = MenuRequest.model_validate({
        **base.request_snapshot.model_dump(),
        "week_key": "2026-12-01-P31", "start_date": date(2026, 12, 1),
        "duration_days": 31, "shopping_date": date(2026, 11, 30),
    })
    entries = [
        entry.model_copy(update={"day": entry.day + week * 7})
        for week in range(5) for entry in base.entries if entry.day + week * 7 < 31
    ]
    plan = base.model_copy(update={
        "week_key": request.week_key, "request_snapshot": request, "entries": entries,
    })
    plan_id = _store_plan(alembic_factory, plan)
    auto = tmp_path / "out" / "week-2026-12-01-P31-r1-compact.pdf"
    assert runner.get(f"/pdf/compact?id={plan_id}").status_code == 200
    with _pdf_document(auto) as document:
        assert document[0].rect.width < document[0].rect.height  # 31 день — книжный
    forced = tmp_path / "out" / "week-2026-12-01-P31-r1-landscape.pdf"
    assert runner.get(f"/pdf/compact?id={plan_id}&format=landscape").status_code == 200
    with _pdf_document(forced) as document:
        assert document[0].rect.width > document[0].rect.height


def _draft_fixture() -> MenuDraft:
    plan = _plan_fixture()
    return MenuDraft(
        request_snapshot=plan.request_snapshot, entries=plan.entries,
        recipe_snapshots=plan.recipe_snapshots, price_snapshot=plan.price_snapshot,
        quote=plan.basket_quote,
    )


def test_web_exports_reject_drafts_unknown_and_bad_format(
    runner: TestClient, alembic_factory: sessionmaker[Session],
) -> None:
    plan_id = _store_plan(alembic_factory, _plan_fixture())
    draft_id = _store_plan(
        alembic_factory, _draft_fixture(), state="draft", is_active=0, revision=2,
    )
    assert runner.get(f"/pdf/compact?id={draft_id}").status_code == 409
    assert runner.get(f"/shopping/csv?id={draft_id}").status_code == 409
    assert runner.get(f"/shopping/pdf/print?id={draft_id}").status_code == 409
    assert runner.get("/pdf/compact?id=9999").status_code == 404
    assert runner.get("/pdf/compact?week=2099-W01").status_code == 404
    assert runner.get("/pdf/compact").status_code == 404
    assert runner.get(f"/pdf/compact?id={plan_id}&format=poster").status_code == 422


def test_web_route_resolves_active_plan_by_week(
    runner: TestClient, alembic_factory: sessionmaker[Session],
) -> None:
    _store_plan(alembic_factory, _plan_fixture())
    csv_response = runner.get("/shopping/csv?week=2026-W50")
    assert csv_response.status_code == 200
    assert csv_response.content.startswith(b"\xef\xbb\xbf")


def test_web_shopping_csv_route(
    runner: TestClient, alembic_factory: sessionmaker[Session],
) -> None:
    plan_id = _store_plan(alembic_factory, _plan_fixture())
    response = runner.get(f"/shopping/csv?id={plan_id}")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="week-2026-W50-r1-shopping.csv"')
    assert "filename*=UTF-8''week-2026-W50-r1-shopping.csv" in disposition
    assert response.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
    assert tuple(rows[0]) == CSV_COLUMNS
    assert rows[1] == ["Бакалея", "Овсянка 900г", "3600", "г", ""]
    assert runner.get("/shopping/csv?id=9999").status_code == 404


def test_web_shopping_print_and_blank_routes(
    runner: TestClient, alembic_factory: sessionmaker[Session], tmp_path: Path,
) -> None:
    plan_id = _store_plan(alembic_factory, _plan_fixture())
    printed = runner.get(f"/shopping/pdf/print?id={plan_id}")
    assert printed.status_code == 200, printed.text
    assert printed.headers["content-type"] == "application/pdf"
    target = tmp_path / "out" / "week-2026-W50-r1-shopping-print.pdf"
    assert target.exists()
    text = _pdf_text(target)
    assert "☐" in text and "Овсянка 900г" in text and "Куплено" in text
    blank = runner.get(f"/shopping/pdf/print?id={plan_id}&blank=1")
    assert blank.status_code == 200
    blank_target = tmp_path / "out" / "week-2026-W50-r1-shopping-blank.pdf"
    assert blank_target.exists()
    blank_text = _pdf_text(blank_target)
    assert "☐" in blank_text
    assert "399.96" not in blank_text and "₽" not in blank_text
    assert "Куплено" in blank_text


def test_web_foreign_router_paths_are_not_intercepted(runner: TestClient) -> None:
    """Роутер exports не перехватывает прежние `/pdf`/`/shopping/pdf` из pages."""
    assert runner.get("/pdf?id=1").status_code == 404
    assert runner.get("/shopping/pdf?id=1").status_code == 404
    assert runner.get("/shopping?id=1").status_code == 404
    # Доменная ошибка NotFoundUserError наследует LookupError — 404.
    assert issubclass(NotFoundUserError, LookupError)
