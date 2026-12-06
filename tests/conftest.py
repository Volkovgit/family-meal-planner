"""Общие фикстуры: временная БД, сессии, настройки без сети."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import create_all, make_engine, make_session_factory


@pytest.fixture()
def db_engine(tmp_path: Path):
    engine = make_engine(tmp_path / "test.db")
    create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session_factory(db_engine) -> sessionmaker[Session]:
    return make_session_factory(db_engine)


@pytest.fixture()
def session(session_factory) -> Iterator[Session]:
    s = session_factory()
    try:
        yield s
        s.commit()
    finally:
        s.close()


@pytest.fixture(autouse=True)
def forbid_live_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """MockTransport и ASGI разрешены; случайная живая HTTP-сеть в pytest запрещена."""
    import httpx

    def blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("Живой HTTP запрещён в офлайн-тестах; используйте MockTransport")

    async def blocked_async(*args: object, **kwargs: object) -> None:
        blocked()

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)
