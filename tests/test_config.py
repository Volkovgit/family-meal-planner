"""Чтение config.toml: BOM от «Блокнота» и понятные сообщения об ошибках (E2E-08)."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.config import load_settings


def test_config_with_utf8_bom_is_read(tmp_path: Path) -> None:
    """Файл, сохранённый Блокнотом с BOM, не должен ломать запуск."""
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xef\xbb\xbf" + b'log_level = "DEBUG"\n')
    settings = load_settings(path)
    assert settings.get("log_level") == "DEBUG"


def test_config_without_bom_is_read(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('log_level = "WARNING"\n', encoding="utf-8")
    assert load_settings(path).get("log_level") == "WARNING"


def test_broken_toml_reports_russian_message(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xef\xbb\xbf" + b"log_level = \n")
    with pytest.raises(ValueError, match=r"config\.toml: .*некорректный TOML или BOM"):
        load_settings(path)


def test_unknown_key_keeps_russian_message(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('unknown_setting = 1\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"Неизвестный ключ config\.toml: unknown_setting"):
        load_settings(path)


def test_cli_reports_config_error_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typer.testing import CliRunner

    from app.cli import app

    path = tmp_path / "config.toml"
    path.write_bytes(b"log_level = \n")
    monkeypatch.setenv("MP_CONFIG", str(path))
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 1
    assert "Ошибка конфигурации" in result.output
    assert "некорректный TOML или BOM" in result.output
