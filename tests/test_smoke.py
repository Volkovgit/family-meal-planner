"""M0: PDF-smoke с кириллицей и /health."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings, setup_native_libs


@pytest.fixture(scope="module", autouse=True)
def _native():
    setup_native_libs(load_settings())


def test_health():
    from app.main import app

    client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_pdf_cyrillic_smoke(tmp_path: Path):
    from weasyprint import HTML

    target = tmp_path / "smoke.pdf"
    HTML(string="<h1>Меню недели</h1><p>Борщ со сметаной — 350 г, 420 ккал</p>").write_pdf(
        target
    )
    data = target.read_bytes()
    assert data.startswith(b"%PDF")
    assert len(data) > 2000  # шрифт встроен
