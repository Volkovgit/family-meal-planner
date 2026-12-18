"""Браузерный e2e: настоящий uvicorn, временная БД и скриншот на каждом шаге.

Сервер запускается один раз на сессию в отдельном процессе. Тестовый процесс
не ходит в сеть через httpx (это запрещает корневой conftest), поэтому
готовность проверяется стандартным urllib. Конфиг со всеми абсолютными
путями лежит во временном каталоге и передаётся через MP_CONFIG.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest

if TYPE_CHECKING:
    from playwright.sync_api import Page

    from tests.e2e.artifacts import Steps

REPO_ROOT = Path(__file__).resolve().parents[2]
REPORTS_DIR = REPO_ROOT / "reports" / "e2e"
SEED_BUNDLE = REPO_ROOT / "data" / "seed" / "acceptance-bundle.json"
SERVER_START_TIMEOUT_S = 60.0
PAGE_TIMEOUT_MS = 300_000


@dataclass(frozen=True)
class E2EServer:
    base_url: str
    tmp_dir: Path
    config_path: Path
    db_path: Path
    out_dir: Path
    reports_dir: Path
    server_log: Path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _toml_path(path: Path) -> str:
    return '"' + path.as_posix().replace('"', '\\"') + '"'


def _write_config(root: Path) -> tuple[Path, E2EServer]:
    paths = {
        "db_path": root / "db" / "mp.db",
        "backup_dir": root / "backups",
        "log_dir": root / "logs",
        "out_dir": root / "out",
        "raw_dir": root / "raw",
        "imports_dir": root / "imports",
        "seed_dir": root / "seed",
        "source_checks_dir": root / "source-checks",
        "vkusvill_dir": root / "vkusvill",
    }
    for key, path in paths.items():
        (path.parent if key == "db_path" else path).mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    config_path = root / "config.toml"
    lines = ["# Временный конфиг e2e: только абсолютные пути."]
    lines.extend(f"{key} = {_toml_path(path)}" for key, path in paths.items())
    lines.extend([
        "backup_keep = 2",
        "log_level = \"INFO\"",
        "automatic_price_refresh = false",
        # Простой поток берёт свой бюджет 240 с; запас нужен для валидации.
        "planner_deadline_s = 240.0",
        "planner_deadline_per_slot_s = 1.5",
        "planner_deadline_max_s = 300.0",
    ])
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config_path, E2EServer(
        base_url="",
        tmp_dir=root,
        config_path=config_path,
        db_path=paths["db_path"],
        out_dir=paths["out_dir"],
        reports_dir=REPORTS_DIR,
        server_log=REPORTS_DIR / "server.log",
    )


def _prepare_database(config_path: Path) -> None:
    """Alembic head, приёмочный каталог и неделя для визуальных страниц."""
    from app.config import load_settings
    from app.db.migrate import initialize_database
    from app.db.session import make_engine, make_session_factory, session_scope
    from app.services.contracts import FamilyProfile, Member
    from app.services.profile.service import ProfileService
    from app.services.recipes.bundle import CatalogBundle, import_bundle
    from app.services.recipes.service import CatalogService

    settings = load_settings(config_path)
    initialize_database(settings)
    bundle = CatalogBundle.model_validate_json(SEED_BUNDLE.read_text(encoding="utf-8"))
    approved = sum(1 for recipe in bundle.recipes if recipe.status == "approved")
    assert approved == 60, f"acceptance-bundle: ожидалось 60 approved, пришло {approved}"

    engine = make_engine(settings.path("db_path"))
    try:
        factory = make_session_factory(engine)
        with session_scope(factory) as session:
            import_bundle(session, bundle)
            stored = CatalogService(session).list_recipes(status="approved")
            assert len(stored) == 60, f"после импорта approved-рецептов {len(stored)}, а не 60"

            tool_ids = sorted(
                tool.id for tool in CatalogService(session).list_tools()
                if tool.usage != "inventory"
            )
            profile = ProfileService(session)
            profile.save_profile(FamilyProfile(
                members=[
                    Member(id="e2e-1", label="Аня", kcal_target=1800),
                    Member(id="e2e-2", label="Борис", kcal_target=2400),
                ],
                restrictions_answered=True,
                tools_answered=True,
                available_tool_ids=tool_ids,
            ))
            moscow = datetime.now(ZoneInfo("Europe/Moscow"))
            iso = moscow.date().isocalendar()
            week_key = f"{iso.year}-W{iso.week:02d}"
            week_start = date.fromisocalendar(iso.year, iso.week, 1)
            request = profile.new_week_request(
                week_key=week_key, start_date=week_start, duration_days=7,
            )
            profile.save_week_request(request)
    finally:
        engine.dispose()


def _wait_ready(process: subprocess.Popen[bytes], url: str, log_path: Path) -> None:
    deadline = time.monotonic() + SERVER_START_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            pass
        time.sleep(0.2)
    tail = ""
    if log_path.exists():
        tail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
    if process.poll() is not None:
        raise RuntimeError(
            f"uvicorn завершился до готовности (код {process.returncode}).\n{tail}"
        )
    raise RuntimeError(f"uvicorn не ответил на /health за {SERVER_START_TIMEOUT_S:.0f} с.\n{tail}")


@pytest.fixture(scope="session")
def e2e_server(tmp_path_factory: pytest.TempPathFactory) -> E2EServer:
    root = tmp_path_factory.mktemp("e2e")
    config_path, server = _write_config(root)
    _prepare_database(config_path)
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    env["MP_CONFIG"] = str(config_path)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(REPO_ROOT), env.get("PYTHONPATH", "")) if part
    )
    with server.server_log.open("wb") as log_file:
        process = subprocess.Popen(
            [
                sys.executable, "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", str(port),
                "--log-level", "info",
            ],
            cwd=REPO_ROOT,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_ready(process, base_url, server.server_log)
            yield E2EServer(
                base_url=base_url,
                tmp_dir=server.tmp_dir,
                config_path=server.config_path,
                db_path=server.db_path,
                out_dir=server.out_dir,
                reports_dir=server.reports_dir,
                server_log=server.server_log,
            )
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


@pytest.fixture(scope="session")
def e2e_base_url(e2e_server: E2EServer) -> str:
    return e2e_server.base_url


@pytest.fixture()
def browser_context_args(browser_context_args: dict[str, object]) -> dict[str, object]:
    """Единый визуальный контекст: без пиксельных сравнений между ОС."""
    return {
        **browser_context_args,
        "viewport": {"width": 1440, "height": 1000},
        "locale": "ru-RU",
        "timezone_id": "Europe/Moscow",
        "reduced_motion": "reduce",
        "color_scheme": "light",
        "accept_downloads": True,
    }


@pytest.fixture()
def page(page: Page) -> Page:
    """Страница с бюджетом генерации 240 с и ожиданием навигации до 300 с."""
    page.set_default_timeout(PAGE_TIMEOUT_MS)
    page.set_default_navigation_timeout(PAGE_TIMEOUT_MS)
    return page


@pytest.fixture()
def steps(page: Page, request: pytest.FixtureRequest, extras: object, e2e_server: E2EServer) -> Steps:
    from tests.e2e.artifacts import Steps

    # pytest-html'шный ExtrasStash: у него есть append(), как требует плагин.
    return Steps(
        page=page,
        extras=extras,  # type: ignore[arg-type]
        screenshots_dir=e2e_server.reports_dir / "screenshots",
        prefix=request.node.name,
    )
