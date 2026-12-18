"""Импорт рецептов по URL из веб-интерфейса и страница «Мои рецепты» (P2-06).

Импорт доступен только в админ-режиме (`mp_mode=admin`), как и остальные
разделы настройки каталога. Карточка сохраняется со статусом `needs_review`
и утверждается отдельно в каталоге. Ошибки блокировки источника (`SourceBlocked`)
и проверки ссылки показываются понятным текстом, без трассировки.

Маршруты объявляются до `pages_router` (см. `app/main.py`), чтобы
`/recipes/import` не перехватывался шаблоном `/recipes/{recipe_id}`.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.db.session import session_scope
from app.log import get_logger
from app.services.recipes.service import CatalogService
from app.services.recipes.url_import import import_recipe_from_url, own_recipes
from app.web.forms import text
from app.web.routes.pages import Posted, _factory, _redirect, templates

log = get_logger(__name__)
router = APIRouter()

_ADMIN_ONLY = "Импорт рецептов по ссылке доступен только в режиме администратора."


def _admin_mode(request: Request) -> bool:
    """Режим интерфейса: админ-разделы открываются только с cookie `mp_mode=admin`."""
    return request.cookies.get("mp_mode") == "admin"


def _raw_dir(request: Request) -> Path:
    raw_dir = request.app.state.settings.path("raw_dir")
    assert isinstance(raw_dir, Path)
    return raw_dir


@router.get("/recipes/import", response_class=HTMLResponse)
def import_page(request: Request, imported: int | None = None) -> HTMLResponse:
    """Форма «Импортировать рецепт по ссылке» (только админ-режим)."""
    if not _admin_mode(request):
        return templates.TemplateResponse(request, "recipes_import.html", {"admin_mode": False})
    imported_recipe = None
    needs_review_count = 0
    with session_scope(_factory(request)) as session:
        catalog = CatalogService(session)
        if imported is not None:
            try:
                imported_recipe = catalog.get_recipe(imported)
            except LookupError:
                imported_recipe = None
        needs_review_count = len(catalog.needs_review_queue())
    return templates.TemplateResponse(request, "recipes_import.html", {
        "admin_mode": True,
        "imported": imported_recipe,
        "needs_review_count": needs_review_count,
    })


@router.post("/recipes/import-url")
def import_url(request: Request, form: Posted) -> RedirectResponse:
    """POST ссылки на рецепт: скачать, разобрать и сохранить как `needs_review`.

    Ошибки проверки ссылки, блокировки источника и сети — `BadInputError`
    (HTTP 400 с понятным текстом на странице ошибки).
    """
    if not _admin_mode(request):
        raise HTTPException(403, _ADMIN_ONLY)
    url = text(form, "url")
    with session_scope(_factory(request)) as session:
        result = import_recipe_from_url(session, url, _raw_dir(request))
        recipe_id = result.recipe.id
        log.info("web import-url: recipe id=%s existed=%s", recipe_id, result.existed)
    return _redirect(f"/recipes/import?imported={recipe_id}")


@router.get("/my-recipes", response_class=HTMLResponse)
def my_recipes(request: Request) -> HTMLResponse:
    """«Мои рецепты»: карточки каталога без демонстрационных, новые сверху."""
    with session_scope(_factory(request)) as session:
        recipes = own_recipes(session)
    return templates.TemplateResponse(request, "my_recipes.html", {"recipes": recipes})
