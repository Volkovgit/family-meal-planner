"""Сессия без авторизации: случайный cookie-id для локальных оценок.

Cookie HttpOnly, SameSite=Lax, живёт год. Это не вход в систему: любой
браузер на этой машине получает свою сессию, данные лежат в локальной БД.
"""
from __future__ import annotations

import re
import secrets

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

COOKIE = "mp_session"
_MAX_AGE = 365 * 24 * 60 * 60
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")


class SessionMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        existing = request.cookies.get(COOKIE, "")
        session_id = existing if _TOKEN_RE.fullmatch(existing) else secrets.token_urlsafe(32)
        request.state.session_id = session_id
        response = await call_next(request)
        if session_id != existing:
            response.set_cookie(
                COOKIE, session_id, httponly=True, samesite="lax", max_age=_MAX_AGE,
                secure=request.url.scheme == "https",
            )
        return response
