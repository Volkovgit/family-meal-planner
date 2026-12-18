"""Печатные форматы и выгрузки меню и списка покупок (P2-05).

Маршруты-надстройка над существующими `/pdf` и `/shopping/pdf` из `pages.py`:
старые ссылки не меняются, добавлены новые форматы.

* `GET /pdf/compact?id=…` — компактный PDF «на холодильник» (сетка
  «день × приём»: названия блюд и порции, без шагов, версии и цен);
  для недели — альбомный A4, для 31 дня — книжный A4; `format` принимает
  `compact` (по умолчанию) или `landscape`.
* `GET /shopping/pdf/print?id=…` — список покупок для печати с квадратиком `☐`
  в колонке «Куплено»; `blank=1` — пустой бланк для распечатки (без отметок и сумм).
* `GET /shopping/csv?id=…` — CSV списка покупок (UTF-8 с BOM, `;`-разделитель).

Роутер подключается в `app/main.py` до `pages_router` (пути `/pdf/compact`,
`/shopping/pdf/print`, `/shopping/csv` уникальны и не перехватываются `/pdf`
или `/shopping/pdf`).
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import load_settings
from app.db.models import PlanRow, WeekRequestRow
from app.db.session import session_scope
from app.errors import NotFoundUserError
from app.services.contracts import MenuPlan
from app.services.planner.service import PlannerService
from app.services.report.compact import (
    content_disposition,
    render_compact_pdf,
    render_shopping_print_pdf,
    shopping_csv,
    shopping_csv_filename,
)
from app.web.routes.pages import _factory

router = APIRouter()

CompactFormat = Literal["compact", "landscape"]


def _accepted_plan(session: Session, week: str | None, plan_id: int | None) -> tuple[int, MenuPlan]:
    """Принятый (не черновик) `MenuPlan` по id или активному плану недели."""
    if plan_id is None:
        if not week:
            raise NotFoundUserError("Нет принятого меню")
        plan_id = session.scalar(select(PlanRow.id).join(WeekRequestRow).where(
            WeekRequestRow.week_key == week, PlanRow.is_active == 1,
        ))
        if plan_id is None:
            raise NotFoundUserError("Нет принятого меню")
    row = session.get(PlanRow, plan_id)
    if row is None:
        raise NotFoundUserError("Меню не найдено")
    document = PlannerService(session).get_document(plan_id)
    if not isinstance(document, MenuPlan):
        raise HTTPException(
            409, "Это черновик; выгрузить можно только принятое меню",
        )
    return plan_id, document


def _out_dir(request: Request) -> Path:
    """Каталог выгрузок: из настроек приложения, иначе из конфигурации."""
    settings = getattr(request.app.state, "settings", None)
    if settings is not None and hasattr(settings, "path"):
        resolved = settings.path("out_dir")
        if isinstance(resolved, Path):
            return resolved
    return load_settings().path("out_dir")


def _shopping_checks(request: Request, plan_id: int) -> dict[int, bool]:
    """Отметки «куплено» из БД (для PDF-выгрузки списка покупок)."""
    with session_scope(_factory(request)) as session:
        return PlannerService(session).shopping_checks(plan_id)


@router.get("/pdf/compact")
def pdf_compact(
    request: Request, week: str | None = None, id: int | None = None,
    format: CompactFormat = "compact",
) -> FileResponse:
    """Компактный PDF «на холодильник»: 1–2 страницы для недели."""
    with session_scope(_factory(request)) as session:
        _, plan = _accepted_plan(session, week, id)
    force_landscape = format == "landscape"
    suffix = "-landscape" if force_landscape else "-compact"
    target = _out_dir(request) / f"week-{plan.week_key}-r{plan.revision}{suffix}.pdf"
    render_compact_pdf(plan, target, landscape=True if force_landscape else None)
    return FileResponse(target, media_type="application/pdf", filename=target.name)


@router.get("/shopping/pdf/print")
def shopping_pdf_print(
    request: Request, week: str | None = None, id: int | None = None, blank: str | None = None,
) -> FileResponse:
    """Список покупок для печати: квадратик `☐`; `blank=1`/`true` — пустой бланк.

    `blank=True` не показывает отметки, суммы и сводку: лист для ручных
    пометок. Обычный `print` сохраняет отметки «куплено» (☐/☑) и цены.
    """
    is_blank = blank in {"1", "true", "on"}
    with session_scope(_factory(request)) as session:
        plan_id, plan = _accepted_plan(session, week, id)
    checks = {} if is_blank else _shopping_checks(request, plan_id)
    suffix = "-blank" if is_blank else "-print"
    target = _out_dir(request) / f"week-{plan.week_key}-r{plan.revision}-shopping{suffix}.pdf"
    render_shopping_print_pdf(plan, target, checks, blank=is_blank)
    return FileResponse(target, media_type="application/pdf", filename=target.name)


@router.get("/shopping/csv")
def shopping_csv_download(
    request: Request, week: str | None = None, id: int | None = None,
) -> Response:
    """CSV списка покупок: отдел, продукт, количество, единица, куплено."""
    with session_scope(_factory(request)) as session:
        _, plan = _accepted_plan(session, week, id)
    return Response(
        content=shopping_csv(plan),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": content_disposition(shopping_csv_filename(plan))},
    )
