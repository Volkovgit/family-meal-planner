"""Новые предпросмотры сохранённого меню без изменения активной ревизии."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from app.db.session import session_scope
from app.services.planner.reprice import reprice
from app.services.prices.planning import CostService
from app.web.forms import integer
from app.web.routes.pages import Posted, _factory, _persist_result, _redirect, _version

router = APIRouter()


@router.post("/reprice")
def reprice_menu(request: Request, form: Posted) -> RedirectResponse:
    with session_scope(_factory(request)) as session:
        service = CostService(session)
        plan_id = integer(form, "plan_id")
        version = integer(form, "version")
        _version(int(service.get_metadata(plan_id)["request_version"]), version)
        result = reprice(service, plan_id)
        draft_id = _persist_result(service, result, version)
        if draft_id is None:
            raise ValueError("; ".join(result.reasons))
    return _redirect(f"/preview?id={draft_id}")
