"""CLI импорта ВкусВилл и отчёт статистики использования."""
from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from app.cli import app as root_app


def test_import_vkusvill_without_dir_fails(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        root_app, ["recipes", "import-vkusvill", "--dir", str(tmp_path / "missing")]
    )
    assert result.exit_code == 1
    assert "сборщик" in result.output


def test_usage_on_empty_database(tmp_path: Path, monkeypatch) -> None:
    from app.commands import common
    from app.config import DEFAULTS, Settings

    values = dict(DEFAULTS)
    values["db_path"] = str(tmp_path / "cli.db")
    values["backup_dir"] = str(tmp_path / "backups")
    settings = Settings(values=values)
    monkeypatch.setattr(common, "load_settings", lambda: settings)
    result = CliRunner().invoke(root_app, ["recipes", "usage"])
    assert result.exit_code == 0, result.output
    assert "не использовались" in result.output


def test_import_vkusvill_reports_created(tmp_path: Path, monkeypatch) -> None:
    from app.commands import common
    from app.config import DEFAULTS, Settings
    from tests.test_vkusvill_import import write_recipe_json

    values = dict(DEFAULTS)
    values["db_path"] = str(tmp_path / "cli.db")
    values["backup_dir"] = str(tmp_path / "backups")
    monkeypatch.setattr(common, "load_settings", lambda: Settings(values=values))
    data = tmp_path / "vkusvill"
    write_recipe_json(data)
    result = CliRunner().invoke(
        root_app, ["recipes", "import-vkusvill", "--dir", str(data), "--approve"]
    )
    assert result.exit_code == 0, result.output
    assert '"created": 1' in result.output
    assert '"approved": 1' in result.output
