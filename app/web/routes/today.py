"""Страница «Сегодня»: что готовить сегодня и отметка «приготовлено» (P2-08).

Маршруты строятся на `CookingService`: активный принятый `MenuPlan`,
день по дате (`request_snapshot.start_date` + индекс дня) и отметки
«приготовлено» в таблице `cooked_marks`. Отметки не меняют снимок плана;
повторный POST того же слота идемпотентен. Роутер подключается в
`app/main.py` до `pages_router` (пути `/today` и `/today/cooked` уникальны).
"""
from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import FormData

from app.db.session import session_scope
from app.errors import BadInputError
from app.log import get_logger
from app.services.cooking import CookingService, parse_today, today_in_moscow
from app.web.forms import integer, text
from app.web.routes.pages import templates
from app.web.security import posted_form

log = get_logger(__name__)
router = APIRouter()
Posted = Annotated[FormData, Depends(posted_form)]


def _factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.session_factory  # type: ignore[no-any-return]


def _session_id(request: Request) -> str:
    session_id = getattr(request.state, "session_id", None)
    if not isinstance(session_id, str) or not session_id:
        raise BadInputError("Сессия не создана; обновите страницу")
    return session_id


def _safe_return_path(value: str, fallback: str) -> str:
    """Разрешить только локальный путь возврата после POST (без схемы и хоста)."""
    raw = value.strip()
    if not raw.startswith("/") or raw.startswith("//"):
        return fallback
    if any(ch in raw for ch in ("\r", "\n", "\\")):
        return fallback
    return raw


def _date_query(value: date | None, raw: str | None) -> str:
    """Суффикс `?date=…` для сохранения выбранного дня при переходе и отметке."""
    if raw is not None and value is not None:
        return f"?date={value.isoformat()}"
    return ""


@router.get("/today", response_class=HTMLResponse)
def today_page(request: Request, date: str | None = None) -> HTMLResponse:
    """Что готовить сегодня: блюда активного меню и отметки «приготовлено».

    `?date=YYYY-MM-DD` — для просмотра другого дня и тестов; кривая дата
    молча игнорируется (показываем сегодняшнюю в `Europe/Moscow`).
    """
    session_id = _session_id(request)
    selected = parse_today(date) or today_in_moscow()
    with session_scope(_factory(request)) as session:
        service = CookingService(session)
        view = service.today(selected, session_id)
        titles = service.recipe_titles(view.plan) if view.plan is not None else {}
        plan = view.plan
        plan_id = view.plan_id
        week = view.week
        day_label = (
            plan.request_snapshot.day_label(view.day_index)
            if plan is not None and view.day_index is not None else None
        )
    suffix = _date_query(selected, date) if date is not None and view.state == "day" else ""
    context: dict[str, object] = {
        "today": view,
        "titles": titles,
        "selected_date": selected,
        "day_label": day_label,
        "plan": plan,
        "plan_id": plan_id,
        "week": week,
        "query_suffix": suffix,
        "return_url": f"/today{suffix}",
    }
    return templates.TemplateResponse(request, "today.html", context)


@router.post("/today/cooked")
def today_cooked(request: Request, form: Posted) -> RedirectResponse:
    """Отметить блюдо «приготовлено» (или снять отметку) и вернуться на «Сегодня»."""
    session_id = _session_id(request)
    plan_id = integer(form, "plan_id")
    day = integer(form, "day")
    meal = text(form, "meal")
    slot_index = integer(form, "slot_index")
    cooked = text(form, "cooked", "1") not in {"0", "false", "off"}
    with session_scope(_factory(request)) as session:
        CookingService(session).set_cooked(
            plan_id, day, meal, slot_index, session_id, cooked=cooked,
        )
    target = _safe_return_path(text(form, "return", ""), "/today")
    return RedirectResponse(target, status_code=303)
