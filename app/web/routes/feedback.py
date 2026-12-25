"""Оценки «нравится / не нравится» в локальной сессии и жалобы на состав (P2-12).

Единая система оценок для `/feedback` и `/recipes` (P2-07): «Нравится» — чаще в меню,
«Не нравится» — убрать из меню; лайк в `/recipes` — это же «избранное».
Оценки привязаны к приёму пищи (`meal_slot`: `any` или конкретный слот).
"""
from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import FormData

from app.db.session import session_scope
from app.errors import BadInputError
from app.services.contracts import FEEDBACK_SCOPES, FeedbackScope, Recipe
from app.services.feedback import FeedbackService, Verdict
from app.services.recipes.service import CatalogService
from app.web.forms import integer, text
from app.web.routes.pages import templates
from app.web.security import posted_form

router = APIRouter()
Posted = Annotated[FormData, Depends(posted_form)]
_VISIBLE = {"approved", "needs_review"}
_REPORT_STATUS_LABELS = {"new": "новая", "seen": "просмотрена", "resolved": "исправлено"}
_SCOPE_LABELS: dict[FeedbackScope, str] = {
    "any": "Все",
    "zavtrak": "Завтрак",
    "obed": "Обед",
    "uzhin": "Ужин",
    "perekus": "Перекус",
}
_SLOT_OPTIONS = tuple((value, _SCOPE_LABELS[value]) for value in FEEDBACK_SCOPES)
_SCOPE_ORDER = {value: index for index, value in enumerate(FEEDBACK_SCOPES)}


def _factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.session_factory  # type: ignore[no-any-return]


def _session_id(request: Request) -> str:
    session_id = getattr(request.state, "session_id", None)
    if not isinstance(session_id, str) or not session_id:
        raise BadInputError("Сессия не создана; обновите страницу")
    return session_id


def _recipes(session: Session) -> list[Recipe]:
    recipes = [
        recipe for recipe in CatalogService(session).list_recipes()
        if recipe.status in _VISIBLE
    ]
    # Сначала карточки с фото/описанием (их и оценивают), затем остальные.
    recipes.sort(key=lambda recipe: (
        not bool(recipe.image or recipe.description), recipe.status != "approved", recipe.id,
    ))
    return recipes


def _scope(value: str) -> FeedbackScope:
    if value not in FEEDBACK_SCOPES:
        raise BadInputError("Неизвестный приём пищи для оценки")
    return value


def _effective(service: FeedbackService, session_id: str, scope: FeedbackScope) -> dict[int, Verdict]:
    """Оценки вкладки: «Все» — сводно по всем слотам, приём — any + переопределение слота."""
    if scope == "any":
        return service.aggregate_verdicts(session_id)
    return service.effective_verdicts(session_id, scope)


@router.get("/feedback", response_class=HTMLResponse)
def feedback_page(
    request: Request, recipe: int | None = None, reset: bool = False, meal: str = "any",
) -> HTMLResponse:
    session_id = _session_id(request)
    scope = _scope(meal)
    with session_scope(_factory(request)) as session:
        recipes = _recipes(session)
        service = FeedbackService(session)
        verdicts = _effective(service, session_id, scope)
        ratings_total = len(service.scoped_verdicts(session_id))
        reports_total = service.reports_count()
    by_id = {item.id: item for item in recipes}
    current = by_id.get(recipe) if recipe is not None else None
    if current is None:
        current = next((item for item in recipes if item.id not in verdicts), None)
    liked = sum(1 for verdict in verdicts.values() if verdict == "like")
    disliked = sum(1 for verdict in verdicts.values() if verdict == "dislike")
    return templates.TemplateResponse(request, "feedback.html", {
        "confirm_reset": False,
        "current": current,
        "current_verdict": verdicts.get(current.id) if current is not None else None,
        "description": (current.description or "").strip() if current is not None else "",
        "liked": liked,
        "disliked": disliked,
        "total": len(recipes),
        "rated": len(verdicts),
        "ratings_total": ratings_total,
        "reset_done": reset,
        "meal_slot": scope,
        "slot_options": _SLOT_OPTIONS,
        "reports_page": False,
        "reports_total": reports_total,
    })


@router.get("/feedback/rated", response_class=HTMLResponse)
def feedback_rated_page(
    request: Request, updated: bool = False, removed: bool = False,
) -> HTMLResponse:
    session_id = _session_id(request)
    with session_scope(_factory(request)) as session:
        recipes = _recipes(session)
        scoped = FeedbackService(session).scoped_verdicts(session_id)
    grouped: dict[int, list[tuple[FeedbackScope, Verdict]]] = {}
    for (recipe_id, scope), verdict in sorted(
        scoped.items(), key=lambda item: (item[0][0], _SCOPE_ORDER[item[0][1]]),
    ):
        grouped.setdefault(recipe_id, []).append((scope, verdict))
    rated = [
        (recipe, scope, verdict)
        for recipe in recipes
        for scope, verdict in grouped.get(recipe.id, ())
    ]
    return templates.TemplateResponse(request, "feedback_rated.html", {
        "rated": rated,
        "rated_recipes": len({recipe.id for recipe, _, _ in rated}),
        "ratings_total": len(rated),
        "liked": sum(1 for _, _, verdict in rated if verdict == "like"),
        "disliked": sum(1 for _, _, verdict in rated if verdict == "dislike"),
        "scope_labels": _SCOPE_LABELS,
        "updated": updated,
        "removed": removed,
    })


@router.get("/feedback/reset-confirm", response_class=HTMLResponse)
def feedback_reset_confirm_page(request: Request) -> HTMLResponse:
    """Страница подтверждения сброса всех оценок: POST — только после явного согласия."""
    session_id = _session_id(request)
    with session_scope(_factory(request)) as session:
        scoped = FeedbackService(session).scoped_verdicts(session_id)
    liked = sum(1 for verdict in scoped.values() if verdict == "like")
    disliked = sum(1 for verdict in scoped.values() if verdict == "dislike")
    ratings_total = len(scoped)
    return templates.TemplateResponse(request, "feedback.html", {
        "confirm_reset": True,
        "current": None,
        "current_verdict": None,
        "meal_slot": "any",
        "slot_options": _SLOT_OPTIONS,
        "description": "",
        "liked": liked,
        "disliked": disliked,
        "total": 0,
        "rated": ratings_total,
        "ratings_total": ratings_total,
        "reset_done": False,
        "reports_page": False,
        "reports_total": 0,
    })


@router.post("/feedback/vote")
def vote(request: Request, form: Posted) -> Response:
    session_id = _session_id(request)
    recipe_id = integer(form, "recipe_id")
    verdict = text(form, "verdict")
    if verdict not in {"like", "dislike"}:
        raise BadInputError("Неизвестная оценка")
    slot = _scope(text(form, "meal_slot") or "any")
    with session_scope(_factory(request)) as session:
        FeedbackService(session).set_verdict(
            session_id, recipe_id, cast(Verdict, verdict), meal_slot=slot,
        )
    if request.headers.get("x-requested-with", "").casefold() == "fetch":
        return Response(status_code=204)
    source = text(form, "source")
    if source == "rated":
        return RedirectResponse("/feedback/rated?updated=1", status_code=303)
    if source == "recipes":
        return RedirectResponse(f"/recipes#recipe-{recipe_id}", status_code=303)
    location = "/feedback" if slot == "any" else f"/feedback?meal={slot}"
    return RedirectResponse(location, status_code=303)


@router.post("/feedback/remove")
def remove(request: Request, form: Posted) -> RedirectResponse:
    session_id = _session_id(request)
    recipe_id = integer(form, "recipe_id")
    raw_slot = text(form, "meal_slot")
    slot = _scope(raw_slot) if raw_slot else None
    with session_scope(_factory(request)) as session:
        FeedbackService(session).remove_verdict(session_id, recipe_id, meal_slot=slot)
    return RedirectResponse("/feedback/rated?removed=1", status_code=303)


@router.post("/feedback/reset")
def reset(request: Request, form: Posted) -> RedirectResponse:
    del form
    session_id = _session_id(request)
    with session_scope(_factory(request)) as session:
        FeedbackService(session).reset(session_id)
    return RedirectResponse("/feedback?reset=1", status_code=303)


@router.post("/recipes/{recipe_id}/report")
def report_recipe(request: Request, recipe_id: int, form: Posted) -> RedirectResponse:
    """Сообщить об ошибке в составе рецепта (P2-12): сохранить текст и вернуться к карточке."""
    session_id = _session_id(request)
    raw_text = text(form, "text")
    with session_scope(_factory(request)) as session:
        FeedbackService(session).add_report(session_id, recipe_id, raw_text)
    return RedirectResponse(f"/recipes/{recipe_id}?reported=1#report-composition", status_code=303)


@router.get("/feedback/reports", response_class=HTMLResponse)
def feedback_reports_page(request: Request) -> HTMLResponse:
    """Жалобы на состав рецептов: всегда доступный список сообщений."""
    with session_scope(_factory(request)) as session:
        service = FeedbackService(session)
        reports = service.list_reports()
        reports_total = service.reports_count()
    return templates.TemplateResponse(request, "feedback.html", {
        "confirm_reset": False,
        "meal_slot": "any",
        "slot_options": _SLOT_OPTIONS,
        "reports_page": True,
        "reports": reports,
        "reports_total": reports_total,
        "status_labels": _REPORT_STATUS_LABELS,
        "current": None, "liked": 0, "disliked": 0, "total": 0, "rated": 0,
        "reset_done": False,
    })
