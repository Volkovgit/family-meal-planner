"""FastAPI-приложение: веб-интерфейс и /health."""
from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import ensure_dirs, load_settings, setup_native_libs
from app.db.maintenance import application_lock
from app.db.migrate import database_access
from app.db.session import make_engine, make_session_factory
from app.errors import FieldError, UserError
from app.log import get_logger, setup_logging
from app.web.routes.feedback import router as feedback_router
from app.web.routes.pages import router as pages_router
from app.web.routes.pages import templates
from app.web.routes.prices_refresh import router as prices_refresh_router
from app.web.routes.start import router as start_router
from app.web.security import LocalOnlyMiddleware
from app.web.session import SessionMiddleware

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    try:
        settings = load_settings()
    except ValueError as exc:
        log.error("app: не удалось прочитать config.toml — %s", exc)
        raise ValueError(f"Ошибка конфигурации: {exc}") from exc
    ensure_dirs(settings)
    setup_native_libs(settings)
    setup_logging(settings)
    refresh_enabled = settings.get("automatic_price_refresh")
    if not isinstance(refresh_enabled, bool):
        raise ValueError("automatic_price_refresh должен быть true или false")
    server_path = settings.path("db_path").with_suffix(".server")
    with application_lock(server_path), database_access(settings):
        engine = make_engine(settings.path("db_path"))
        application.state.session_factory = make_session_factory(engine)
        application.state.settings = settings
        log.info("app: запуск, корень %s", settings.root)
        updater_task: asyncio.Task[None] | None = None
        stop = None
        if refresh_enabled:
            from app.scheduler import WeeklyPriceUpdater

            stop = asyncio.Event()
            updater = WeeklyPriceUpdater(application.state.session_factory)
            updater_task = asyncio.create_task(updater.run(stop), name="weekly-price-refresh")
        try:
            yield
        finally:
            try:
                if updater_task is not None:
                    assert stop is not None
                    stop.set()
                    updater_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await updater_task
            finally:
                engine.dispose()
                log.info("app: остановка")


# Публичный хостинг завершает TLS на edge и проксирует запросы только через
# Caddy с loopback-адреса. Host всё равно проверяем отдельно: env расширяет
# список явных имён, wildcard запрещён, чтобы не открыть DNS-rebinding.
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")


def _allowed_hosts() -> list[str]:
    """Список разрешённых Host: loopback-имена плюс явные значения MP_ALLOWED_HOSTS."""
    allowed = list(_LOOPBACK_HOSTS)
    for item in os.environ.get("MP_ALLOWED_HOSTS", "").split(","):
        host = item.strip()
        if not host:
            continue
        if "*" in host:
            raise ValueError("MP_ALLOWED_HOSTS: шаблоны с '*' запрещены")
        if host not in allowed:
            allowed.append(host)
    return allowed


app = FastAPI(title="mp — семейный планировщик питания", lifespan=lifespan)

app.add_middleware(LocalOnlyMiddleware)
app.add_middleware(SessionMiddleware)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts())
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "web" / "static")), name="static")
# start_router объявляет "/" → "/start"; в FastAPI первый совпавший маршрут
# выигрывает, поэтому подключаем его раньше pages_router, чтобы прежний
# pages.index("/") стал недостижим — это ожидаемо для простого потока.
app.include_router(start_router)
app.include_router(feedback_router)
app.include_router(pages_router)
app.include_router(prices_refresh_router)


# Заголовки страниц ошибки по статусу. Ключа title в контексте нет, если
# для статуса не задан заголовок: шаблон сам подставляет общий текст. Явный
# `title: None` не передаём никогда — иначе в <title>/<h1> попадает «None».
_HTTP_TITLES = {
    403: "Доступ запрещён",
    404: "Не найдено",
    409: "Данные изменились",
}


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException) -> HTMLResponse:
    message = {
        "Not Found": "Страница не найдена",
        "Method Not Allowed": "Такое действие недоступно по этому адресу",
    }.get(exc.detail, exc.detail)
    context: dict[str, object] = {"message": message}
    title = _HTTP_TITLES.get(exc.status_code)
    if title:
        context["title"] = title
    return templates.TemplateResponse(
        request, "error.html", context,
        status_code=exc.status_code, headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "error.html",
        {
            "message": "Проверьте параметры страницы или вернитесь к планированию недели.",
            "validation_issues": [
                f"{'.'.join(str(part) for part in issue['loc'])}: {issue['msg']}"
                for issue in exc.errors()
            ],
        },
        status_code=422,
    )


@app.exception_handler(FieldError)
async def field_error(request: Request, exc: FieldError) -> HTMLResponse:
    """Ошибка валидации формы: показываем её рядом с блоком, не теряя ввод."""
    log.info("web: ошибка формы: %s", exc.user_message)
    return templates.TemplateResponse(
        request, "error.html",
        {
            "message": exc.user_message,
            "field_error": exc.user_message,
            "field": exc.field,
            "anchor": exc.anchor,
        },
        status_code=exc.status_code,
    )


@app.exception_handler(UserError)
async def user_error(request: Request, exc: UserError) -> HTMLResponse:
    """Доменная ошибка с готовым текстом: подробности — только в лог."""
    log.warning("web: %s", exc)
    context: dict[str, object] = {"message": exc.user_message}
    # title=None у базового UserError/BadInputError: ключ не передаём, шаблон
    # подставит «Не удалось выполнить действие» вместо литерала «None».
    if exc.title:
        context["title"] = exc.title
    return templates.TemplateResponse(
        request, "error.html",
        context,
        status_code=exc.status_code,
    )


@app.exception_handler(ValueError)
async def invalid_input(request: Request, exc: ValueError) -> HTMLResponse:
    """Технический ValueError: пользователь видит общий текст, детали идут в лог."""
    log.warning("web: ValueError: %s", exc)
    status = 409 if any(word in str(exc).casefold() for word in ("конфликт", "устаревш")) else 400
    message = (
        "Данные изменились, пока вы работали со страницей. Обновите её и повторите действие."
        if status == 409
        else "Не удалось выполнить действие. Проверьте введённые данные и попробуйте ещё раз."
    )
    context: dict[str, object] = {"message": message}
    if status == 409:
        context["title"] = _HTTP_TITLES[409]
    return templates.TemplateResponse(request, "error.html", context, status_code=status)


@app.exception_handler(LookupError)
async def not_found(request: Request, exc: LookupError) -> HTMLResponse:
    log.info("web: не найдено: %s", exc)
    return templates.TemplateResponse(
        request, "error.html",
        {"message": "Запрошенные данные не найдены.", "title": "Не найдено"},
        status_code=404,
    )


@app.exception_handler(IntegrityError)
async def concurrent_change(request: Request, exc: IntegrityError) -> HTMLResponse:
    log.warning("web: конфликт данных: %s", exc.orig)
    return templates.TemplateResponse(
        request, "error.html",
        {"message": "Данные уже изменены или такое значение существует. Обновите страницу."},
        status_code=409,
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
