"""Loopback-only HTTP, same-origin mutations and double-submit CSRF tokens."""
from __future__ import annotations

import ipaddress
import secrets
from urllib.parse import parse_qsl, urlsplit

from fastapi import HTTPException, Request
from starlette.datastructures import FormData, UploadFile
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

COOKIE = "mp_csrf"


class LocalOnlyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        client = request.client
        try:
            local = client is not None and ipaddress.ip_address(client.host).is_loopback
        except ValueError:
            local = False
        if not local:
            return Response("Доступ разрешён только с этого компьютера", status_code=403)
        origin = request.headers.get("origin")
        if origin is not None:
            parsed = urlsplit(origin)
            if parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc:
                return Response("Недопустимый Origin", status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return Response("Межсайтовые запросы запрещены", status_code=403)
        token = request.cookies.get(COOKIE) or secrets.token_urlsafe(32)
        request.state.csrf_token = token
        response = await call_next(request)
        if COOKIE not in request.cookies:
            response.set_cookie(
                COOKIE, token, httponly=True, samesite="strict", secure=request.url.scheme == "https",
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response


async def posted_form(request: Request) -> FormData:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Ожидается HTML-форма application/x-www-form-urlencoded")
    body = await request.body()
    if len(body) > 2_000_000:
        raise HTTPException(413, "Форма слишком велика")
    items: list[tuple[str, str | UploadFile]] = [
        (key, value) for key, value in parse_qsl(body.decode("utf-8"), keep_blank_values=True)
    ]
    form = FormData(items)
    submitted = str(form.get("csrf_token", ""))
    cookie = request.cookies.get(COOKIE, "")
    if not cookie or not secrets.compare_digest(submitted, cookie):
        raise HTTPException(403, "Неверный CSRF token; обновите страницу")
    return form
