"""Оценки «нравится / не нравится» в локальной сессии без авторизации."""
from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import FormData

from app.db.session import session_scope
from app.errors import BadInputError
from app.services.contracts import Recipe
from app.services.feedback import FeedbackService, Verdict
from app.services.recipes.service import CatalogService
from app.web.forms import integer, text
from app.web.routes.pages import templates
from app.web.security import posted_form

router = APIRouter()
Posted = Annotated[FormData, Depends(posted_form)]
_VISIBLE = {"approved", "needs_review"}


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


@router.get("/feedback", response_class=HTMLResponse)
def feedback_page(request: Request, recipe: int | None = None, reset: bool = False) -> HTMLResponse:
    session_id = _session_id(request)
    with session_scope(_factory(request)) as session:
        recipes = _recipes(session)
        verdicts = FeedbackService(session).verdicts(session_id)
    by_id = {item.id: item for item in recipes}
    current = by_id.get(recipe) if recipe is not None else None
    if current is None:
        current = next((item for item in recipes if item.id not in verdicts), None)
    liked = sum(1 for verdict in verdicts.values() if verdict == "like")
    disliked = sum(1 for verdict in verdicts.values() if verdict == "dislike")
    return templates.TemplateResponse(request, "feedback.html", {
        "current": current,
        "current_verdict": verdicts.get(current.id) if current is not None else None,
        "description": (current.description or "").strip() if current is not None else "",
        "liked": liked,
        "disliked": disliked,
        "total": len(recipes),
        "rated": len(verdicts),
        "reset_done": reset,
    })


@router.get("/feedback/rated", response_class=HTMLResponse)
def feedback_rated_page(
    request: Request, updated: bool = False, removed: bool = False,
) -> HTMLResponse:
    session_id = _session_id(request)
    with session_scope(_factory(request)) as session:
        recipes = _recipes(session)
        verdicts = FeedbackService(session).verdicts(session_id)
    rated = [(recipe, verdicts[recipe.id]) for recipe in recipes if recipe.id in verdicts]
    return templates.TemplateResponse(request, "feedback_rated.html", {
        "rated": rated,
        "liked": sum(1 for _, verdict in rated if verdict == "like"),
        "disliked": sum(1 for _, verdict in rated if verdict == "dislike"),
        "updated": updated,
        "removed": removed,
    })


@router.post("/feedback/vote")
def vote(request: Request, form: Posted) -> Response:
    session_id = _session_id(request)
    recipe_id = integer(form, "recipe_id")
    verdict = text(form, "verdict")
    if verdict not in {"like", "dislike"}:
        raise BadInputError("Неизвестная оценка")
    with session_scope(_factory(request)) as session:
        FeedbackService(session).set_verdict(session_id, recipe_id, cast(Verdict, verdict))
    if request.headers.get("x-requested-with", "").casefold() == "fetch":
        return Response(status_code=204)
    source = text(form, "source")
    if source == "rated":
        return RedirectResponse("/feedback/rated?updated=1", status_code=303)
    if source == "recipes":
        return RedirectResponse(f"/recipes#recipe-{recipe_id}", status_code=303)
    return RedirectResponse("/feedback#feedback-stage", status_code=303)


@router.post("/feedback/remove")
def remove(request: Request, form: Posted) -> RedirectResponse:
    session_id = _session_id(request)
    recipe_id = integer(form, "recipe_id")
    with session_scope(_factory(request)) as session:
        FeedbackService(session).remove_verdict(session_id, recipe_id)
    return RedirectResponse("/feedback/rated?removed=1", status_code=303)


@router.post("/feedback/reset")
def reset(request: Request, form: Posted) -> RedirectResponse:
    del form
    session_id = _session_id(request)
    with session_scope(_factory(request)) as session:
        FeedbackService(session).reset(session_id)
    return RedirectResponse("/feedback?reset=1", status_code=303)
