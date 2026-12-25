"""HTTP-доступ: loopback или opt-in LAN, same-origin и double-submit CSRF."""
from __future__ import annotations

import ipaddress
import os
import secrets
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from urllib.parse import parse_qsl, urlsplit

from fastapi import HTTPException, Request
from starlette.datastructures import FormData, UploadFile
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import PlainTextResponse, Response

COOKIE = "mp_csrf"
_LAN_V4: tuple[IPv4Network, ...] = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
    IPv4Network("169.254.0.0/16"),
)
_LAN_V6: tuple[IPv6Network, ...] = (
    IPv6Network("fc00::/7"),
    IPv6Network("fe80::/10"),
)


def _as_ip(host: str) -> IPv4Address | IPv6Address | None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def is_loopback_host(host: str) -> bool:
    address = _as_ip(host)
    return address is not None and address.is_loopback


def is_lan_host(host: str) -> bool:
    address = _as_ip(host)
    if isinstance(address, IPv4Address):
        return address.is_loopback or any(address in network for network in _LAN_V4)
    if isinstance(address, IPv6Address):
        return address.is_loopback or any(address in network for network in _LAN_V6)
    return False


def _request_hostname(request: Request) -> str | None:
    raw = request.headers.get("host", "").strip()
    if not raw:
        return None
    try:
        parsed = urlsplit(f"//{raw}")
        _ = parsed.port
    except ValueError:
        return None
    if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        return None
    return parsed.hostname.lower().rstrip(".") if parsed.hostname else None


def _lan_access(request: Request) -> bool:
    settings = getattr(request.app.state, "settings", None)
    return settings is not None and settings.get("lan_access") is True


def _env_allowed_hosts() -> set[str]:
    """Явные Host из MP_ALLOWED_HOSTS — тот же env, что читает main._allowed_hosts.

    Шаблоны не допускаем даже здесь: TrustedHostMiddleware уже отклонит их при
    сборке приложения, а локальная проверка не должна внезапно открывать wildcard.
    """
    allowed: set[str] = set()
    for item in os.environ.get("MP_ALLOWED_HOSTS", "").split(","):
        host = item.strip().lower().rstrip(".")
        if not host or "*" in host:
            continue
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        allowed.add(host)
    return allowed


def _allowed_request_host(host: str | None, lan: bool) -> bool:
    if host is None:
        return False
    if host == "localhost" or host in _env_allowed_hosts():
        return True
    return is_lan_host(host) if lan else is_loopback_host(host)


def forbidden_page(request: Request, message: str) -> Response:
    """403 как страница error.html, а не голый текст (E2E-15).

    Пользовательские middleware стоят снаружи `ExceptionMiddleware`, поэтому
    `HTTPException` отсюда до HTML-обработчика `main.py` не доходит — шаблон
    рендерим тем же окружением Jinja, что и остальные страницы.
    """
    from app.web.routes.pages import templates

    return templates.TemplateResponse(
        request, "error.html", {"message": message, "title": "Доступ запрещён"},
        status_code=403,
    )


def _safe_back_url(request: Request) -> str | None:
    """Путь возврата из Referer того же origin (только для кнопки «Вернуться назад»)."""
    referer = request.headers.get("referer")
    if not referer:
        return None
    parsed = urlsplit(referer)
    if parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc:
        return None
    if not parsed.path.startswith("/") or parsed.path.startswith("//"):
        return None
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


class LocalOnlyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.back_url = _safe_back_url(request)
        lan = _lan_access(request)
        # В полном приложении Host дополнительно ограничиваем loopback/LAN (или
        # доверяем TrustedHostMiddleware с публичным allowlist). В изолированных
        # middleware-приложениях без настроек Host проверяет TrustedHost снаружи.
        if getattr(request.app.state, "settings", None) is not None:
            host = _request_hostname(request)
            # Публичный Host разрешён, только если он явно в MP_ALLOWED_HOSTS
            # (его же проверяет TrustedHostMiddleware снаружи); loopback/LAN —
            # как раньше. wildcard сюда не попадает.
            if not _allowed_request_host(host, lan):
                return PlainTextResponse("Invalid host header", status_code=400)
        client = request.client
        client_host = client.host if client is not None else ""
        allowed_client = is_lan_host(client_host) if lan else is_loopback_host(client_host)
        if not allowed_client:
            message = (
                "Доступ разрешён только с этого компьютера или локальной сети."
                if lan
                else "Доступ разрешён только с этого компьютера."
            )
            return forbidden_page(request, message)
        origin = request.headers.get("origin")
        if origin is not None:
            parsed = urlsplit(origin)
            if parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc:
                return forbidden_page(request, "Запрос пришёл с другого адреса. Откройте приложение заново.")
        if request.headers.get("sec-fetch-site") == "cross-site":
            return forbidden_page(request, "Межсайтовые запросы запрещены.")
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
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: https:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; object-src 'none'; base-uri 'self'; "
            "frame-ancestors 'none'; form-action 'self'"
        )
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable"
                if "v=" in request.url.query
                else "public, max-age=3600"
            )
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
