"""Общие адаптеры CLI: сессия базы и точный разбор рублей."""
from __future__ import annotations

from contextvars import ContextVar
from decimal import Decimal, InvalidOperation

import typer
from sqlalchemy.orm import Session, sessionmaker

from app.config import load_settings
from app.db.migrate import database_access
from app.db.session import make_engine, make_session_factory

_cli_context: ContextVar[typer.Context] = ContextVar("cli_database_context")


def bind_database_context(context: typer.Context) -> None:
    token = _cli_context.set(context)
    context.call_on_close(lambda: _cli_context.reset(token))


def database_factory() -> sessionmaker[Session]:
    context = _cli_context.get()
    settings = load_settings()
    key = f"database_factory:{settings.path('db_path').resolve()}"
    if key not in context.meta:
        context.with_resource(database_access(settings))
        engine = make_engine(settings.path("db_path"))
        context.call_on_close(engine.dispose)
        context.meta[key] = make_session_factory(engine)
    factory: sessionmaker[Session] = context.meta[key]
    return factory


def money_kopecks(text: str) -> int:
    """Без float и скрытого усечения долей копейки."""
    try:
        value = Decimal(text.replace(",", ".")) * 100
    except InvalidOperation as exc:
        raise typer.BadParameter("Ожидается сумма в рублях") from exc
    if not value.is_finite() or value < 0 or value != value.to_integral_value():
        raise typer.BadParameter("Сумма должна быть неотрицательной и содержать не более двух знаков")
    return int(value)
