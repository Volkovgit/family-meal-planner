"""Проверки Host-allowlist публичного деплоя и loopback-ограничения."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import main
from app.config import DEFAULTS, Settings
from app.web.security import LocalOnlyMiddleware


def _client_for_main(base_url: str, client: tuple[str, int]) -> TestClient:
    """TestClient без lifespan: проверяем только middleware, не БД и не PDF."""
    return TestClient(main.app, base_url=base_url, client=client)


def test_allowed_hosts_defaults_to_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MP_ALLOWED_HOSTS", raising=False)
    assert main._allowed_hosts() == ["localhost", "127.0.0.1", "[::1]"]


def test_allowed_hosts_parses_env_and_deduplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "MP_ALLOWED_HOSTS",
        " demo.onrender.com, mp.example.fly.dev ,localhost, ",
    )
    assert main._allowed_hosts() == [
        "localhost",
        "127.0.0.1",
        "[::1]",
        "demo.onrender.com",
        "mp.example.fly.dev",
    ]


@pytest.mark.parametrize("value", ["*", "*.onrender.com", "demo.example.com,*"])
def test_allowed_hosts_rejects_wildcards(
    monkeypatch: pytest.MonkeyPatch, value: str,
) -> None:
    monkeypatch.setenv("MP_ALLOWED_HOSTS", value)
    with pytest.raises(ValueError, match="шаблоны"):
        main._allowed_hosts()


def test_public_host_allowed_for_loopback_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MP_ALLOWED_HOSTS", "demo.onrender.com")
    application = FastAPI()
    application.state.settings = Settings(values=dict(DEFAULTS))

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    application.add_middleware(LocalOnlyMiddleware)
    application.add_middleware(
        TrustedHostMiddleware, allowed_hosts=main._allowed_hosts(),
    )
    with TestClient(
        application, base_url="http://demo.onrender.com", client=("127.0.0.1", 50000),
    ) as http:
        assert http.get("/health").status_code == 200
        assert http.get(
            "/health", headers={"Host": "demo.onrender.com:443"}
        ).status_code == 200
        assert http.get("/health", headers={"Host": "evil.example"}).status_code == 400


def test_main_app_public_host_with_settings_and_trusted_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Реальный main.app: Host из MP_ALLOWED_HOSTS проходит оба middleware."""
    monkeypatch.setenv("MP_ALLOWED_HOSTS", "demo.onrender.com")
    monkeypatch.setattr(
        main.app.state, "settings", Settings(values=dict(DEFAULTS)), raising=False
    )
    allowed_hosts = main._allowed_hosts()
    middlewares = [
        Middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
        if middleware.cls is TrustedHostMiddleware
        else middleware
        for middleware in main.app.user_middleware
    ]
    monkeypatch.setattr(main.app, "user_middleware", middlewares)
    monkeypatch.setattr(main.app, "middleware_stack", main.app.build_middleware_stack())
    http = _client_for_main("http://demo.onrender.com", ("127.0.0.1", 50000))
    try:
        assert http.get("/health").status_code == 200
        assert http.get("/health", headers={"Host": "evil.example"}).status_code == 400
    finally:
        http.close()


def test_unlisted_public_host_rejected_by_local_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MP_ALLOWED_HOSTS", raising=False)
    application = FastAPI()
    application.state.settings = Settings(values=dict(DEFAULTS))
    application.add_middleware(LocalOnlyMiddleware)

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    with TestClient(
        application, base_url="http://demo.onrender.com", client=("127.0.0.1", 50000),
    ) as http:
        assert http.get("/health").status_code == 400


def test_evil_host_rejected_for_loopback_client() -> None:
    http = _client_for_main("http://127.0.0.1", ("127.0.0.1", 50000))
    try:
        assert http.get("/health", headers={"Host": "evil.example"}).status_code == 400
    finally:
        http.close()


def test_non_loopback_client_forbidden() -> None:
    http = _client_for_main("http://localhost", ("192.0.2.1", 1234))
    try:
        assert http.get("/health").status_code == 403
    finally:
        http.close()


def test_security_headers_static_cache_and_favicon() -> None:
    """CSP на ответах, кэш версионированной статики и 204 на /favicon.ico."""
    http = _client_for_main("http://127.0.0.1", ("127.0.0.1", 50000))
    try:
        health = http.get("/health")
        assert health.status_code == 200
        csp = health.headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert http.get("/favicon.ico").status_code == 204
        versioned = http.get("/static/styles.css?v=abc")
        assert versioned.status_code == 200
        assert "immutable" in versioned.headers["Cache-Control"]
        plain = http.get("/static/styles.css")
        assert plain.status_code == 200
        assert "max-age=3600" in plain.headers["Cache-Control"]
    finally:
        http.close()
