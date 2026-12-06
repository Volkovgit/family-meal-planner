"""Явное обновление цен; сохранённое меню не пересчитывается автоматически."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.services.prices.refresh import refresh_store
from app.web.forms import integer
from app.web.routes.pages import Posted, _factory, templates

router = APIRouter()


@router.post("/prices/update", response_class=HTMLResponse)
async def update_prices(request: Request, form: Posted) -> HTMLResponse:
    report = await refresh_store(_factory(request), integer(form, "store_id"))
    return templates.TemplateResponse(
        request, "price_refresh.html", {
            "report": report,
            "log_path": request.app.state.settings.path("log_dir") / "mp.log",
        },
        status_code=502 if report.status == "error" else 200,
    )
