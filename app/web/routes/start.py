"""Простой поток меню: `/start` → `/menu` (спека 2026-12-07-simple-menu-flow).

Одна линейная страница вместо многошаговой анкеты: кто ест → что нельзя →
на сколько дней. Генерация идёт через `generate_quick_menu` (техника не
спрашивается, порции до трёх). Старые страницы остаются в админ-режиме;
`templates` и `_plan_context` импортируются из `pages` только для чтения.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import FormData

from app.db.session import session_scope
from app.errors import BadInputError
from app.log import get_logger
from app.services.contracts import Member, MenuPlan
from app.services.planner.quick import generate_quick_menu
from app.services.planner.service import PlannerService
from app.services.recipes.service import CatalogService
from app.web.preferences import ingredient_groups
from app.web.routes import pages
from app.web.routes.pages import _plan_context, templates
from app.web.security import posted_form

log = get_logger(__name__)
router = APIRouter()
Posted = Annotated[FormData, Depends(posted_form)]

_DURATIONS = {"7": 7, "31": 31}


@router.get("/")
def home(request: Request, week: str | None = None, period_unknown: bool = False) -> Response:
    """Главная: без периода — простой старт, с периодом — история и анкета.

    У `/?week=…` (ссылки плашек, редиректы старых экранов, история периодов)
    остаётся прежний экран периода: он вызывается прямо из `pages.index`.
    Роутер подключается раньше `pages`, поэтому сам направляет запрос.
    """
    if week is None:
        return RedirectResponse("/start", status_code=303)
    return pages.index(request, week=week, period_unknown=period_unknown)


def _factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.session_factory  # type: ignore[no-any-return]


def _members(form: FormData) -> list[Member]:
    """Пары member_id/member_label/member_kcal; пустые строки пропускаются."""
    ids = form.getlist("member_id")
    labels = form.getlist("member_label")
    kcals = form.getlist("member_kcal")
    members: list[Member] = []
    seen: set[str] = set()
    if not (len(ids) == len(labels) == len(kcals)):
        raise BadInputError("Укажите имя и калорийность каждого человека")
    for member_id, label, kcal in zip(ids, labels, kcals, strict=True):
        raw_id = str(member_id).strip()
        raw_label = str(label).strip()
        raw_kcal = str(kcal).strip()
        if not any((raw_id, raw_label, raw_kcal)):
            continue
        if not raw_label or not raw_kcal:
            raise BadInputError("Укажите имя и калорийность каждого человека")
        try:
            kcal_value = Decimal(raw_kcal.replace(",", "."))
        except ArithmeticError as exc:
            raise BadInputError("Калорийность должна быть числом больше нуля") from exc
        if not kcal_value.is_finite() or kcal_value <= 0:
            raise BadInputError("Калорийность должна быть числом больше нуля")
        # Переданный id переиспользуем, иначе генерируем новый; повтор id — тот же человек.
        resolved = raw_id or f"m{uuid4().hex[:8]}"
        if resolved in seen:
            continue
        seen.add(resolved)
        members.append(Member(id=resolved, label=raw_label, kcal_target=kcal_value))
    if not members:
        raise BadInputError("Укажите имя и калорийность каждого человека")
    return members


def _excluded(form: FormData, known_ids: set[int]) -> list[int]:
    excluded: list[int] = []
    for value in form.getlist("excluded_ingredient_ids"):
        try:
            ingredient_id = int(str(value))
        except (TypeError, ValueError) as exc:
            raise BadInputError("Неизвестный продукт") from exc
        if ingredient_id not in known_ids:
            raise BadInputError("Неизвестный продукт")
        excluded.append(ingredient_id)
    return excluded


def _duration(form: FormData) -> Literal[7, 31]:
    value = str(form.get("duration_days", "7")).strip()
    if value not in _DURATIONS:
        raise BadInputError("Выберите 7 или 31 день")
    return 7 if value == "7" else 31


def _snacks(form: FormData) -> int:
    value = str(form.get("snacks_per_day", "0")).strip()
    if value not in {"0", "1", "2", "3"}:
        raise BadInputError("Перекусов в день: выберите от 0 до 3")
    return int(value)


def _form_context(session: Session) -> dict[str, object]:
    ingredients = CatalogService(session).list_ingredients()
    return {
        "ingredients": ingredients,
        "ingredient_groups": ingredient_groups(ingredients),
    }


@router.get("/start", response_class=HTMLResponse)
def start(request: Request) -> HTMLResponse:
    with session_scope(_factory(request)) as session:
        context = _form_context(session)
    context.update(problems=[])
    return templates.TemplateResponse(request, "start.html", context)


@router.post("/start", response_class=HTMLResponse)
def create_menu(request: Request, form: Posted) -> Response:
    """Собрать меню по простому ответу: ready → `/menu?id=N`, иначе причины."""
    members = _members(form)
    duration = _duration(form)
    snacks = _snacks(form)
    with session_scope(_factory(request)) as session:
        known_ids = {ingredient.id for ingredient in CatalogService(session).list_ingredients()}
        excluded = _excluded(form, known_ids)
        generation = generate_quick_menu(
            session, members=members, excluded_ingredient_ids=excluded,
            duration_days=duration, session_id=request.state.session_id,
            snacks_per_day=snacks,
        )
        plan_id = generation.plan_id
        result = generation.result
        context = _form_context(session)
    log.info(
        "web start: дней=%s, перекусов=%s, статус=%s, план=%s",
        duration, snacks, result.status, plan_id,
    )
    if plan_id is not None:
        return RedirectResponse(f"/menu?id={plan_id}", status_code=303)
    context.update(problems=result.reasons or ["Не удалось подобрать меню; попробуйте изменить условия."])
    return templates.TemplateResponse(request, "start.html", context, status_code=200)


def _draft_problems(document: object) -> list[str]:
    """Причины, по которым меню осталось черновиком (без 500)."""
    problems = list(getattr(document, "issues", []) or [])
    validation = getattr(document, "validation", None)
    if validation is not None and not validation.ok:
        problems.extend(issue.message for issue in validation.issues)
    return problems or ["Меню не удалось составить полностью; попробуйте другие условия."]


@router.get("/menu", response_class=HTMLResponse)
def menu(request: Request, id: int) -> Response:
    """Меню по id: сетка дней × приёмы, ккал на человека и ссылки на PDF/покупки."""
    with session_scope(_factory(request)) as session:
        service = PlannerService(session)
        metadata = service.get_metadata(id)
        document = service.get_document(id)
        if metadata["state"] == "draft" or not isinstance(document, MenuPlan):
            return templates.TemplateResponse(request, "menu.html", {
                "plan": None, "plan_id": id, "period": document.request_snapshot,
                "problems": _draft_problems(document),
            })
        context = _plan_context(session, None, id)
        if isinstance(context, RedirectResponse):
            return context
    return templates.TemplateResponse(request, "menu.html", {
        **context, "period": document.request_snapshot,
    })
