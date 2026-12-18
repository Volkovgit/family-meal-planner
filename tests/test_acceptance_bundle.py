"""Честность коэффициентов бандла приёмки (P1-01): без выдуманных плотностей. (synthetic)"""
from __future__ import annotations

import json
import sqlite3
from decimal import Decimal
from pathlib import Path

from scripts.build_acceptance_seed import (
    bundle,
    normalize_ingredient_document,
    synthetic_coefficients,
    validate_bundle,
)

BUNDLE = Path("data/seed/acceptance-bundle.json")


def _ingredient(name: str = "Картофель", **over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": 1,
        "name": name,
        "unit": "g",
        "department": "овощи-фрукты",
        "purchase_policy": {"kind": "buy", "reason": None},
        "density_g_per_ml": "1",
        "grams_per_piece": "100",
        "source_notes": "RecipeTinEats: 750 g potatoes; цельный картофель.",
    }
    base.update(over)
    return base


def test_unmarked_synthetic_coefficients_are_detected() -> None:
    assert synthetic_coefficients(_ingredient()) == ["density_g_per_ml=1", "grams_per_piece=100"]
    assert synthetic_coefficients(_ingredient(source_notes="synthetic demo")) == []
    assert synthetic_coefficients(_ingredient(
        density_g_per_ml="0.92", grams_per_piece="150",
    )) == []


def test_normalize_marks_and_never_invents_coefficients() -> None:
    normalized = normalize_ingredient_document(_ingredient())
    assert normalized["density_g_per_ml"] == "1"
    assert normalized["grams_per_piece"] == "100"
    notes = str(normalized["source_notes"])
    assert "synthetic" in notes
    assert "источник их не сообщал" in notes
    assert synthetic_coefficients(normalized) == []


def test_normalize_does_not_touch_real_coefficients() -> None:
    original = _ingredient(density_g_per_ml="0.92", grams_per_piece="150")
    normalized = normalize_ingredient_document(original)
    assert normalized == original
    assert "synthetic" not in str(normalized["source_notes"])


def test_normalize_water_becomes_not_purchased_with_reason() -> None:
    normalized = normalize_ingredient_document(_ingredient(
        "Вода водопроводная", unit="ml", id=80,
    ))
    assert normalized["purchase_policy"] == {"kind": "not_purchased", "reason": "вода из крана"}
    existing = normalize_ingredient_document(_ingredient(
        "Вода водопроводная",
        purchase_policy={"kind": "not_purchased", "reason": None},
    ))
    assert existing["purchase_policy"] == {"kind": "not_purchased", "reason": "вода из крана"}


def test_validate_bundle_rejects_fake_coefficients_and_buy_water() -> None:
    problems = validate_bundle({"ingredients": [_ingredient(), _ingredient(
        "Вода водопроводная", id=2,
    )]})
    assert any("synthetic" in problem for problem in problems)
    assert any("вода должна быть not_purchased" in problem for problem in problems)
    clean = validate_bundle({"ingredients": [
        _ingredient(source_notes="synthetic demo"),
        _ingredient("Вода водопроводная", id=2, source_notes="synthetic demo", purchase_policy={
            "kind": "not_purchased", "reason": "вода из крана",
        }),
    ]})
    assert clean == []


def test_normalize_ingredient_name_adds_metric_and_keeps_alias() -> None:
    """«банка 15 oz» получает «≈ 425 г», исходное имя — в aliases (P2-11)."""
    normalized = normalize_ingredient_document(_ingredient(
        "Фасоль чёрная консервированная (банка 15 oz)", source_notes="synthetic demo",
    ))
    assert normalized["name"] == "Фасоль чёрная консервированная (банка 15 oz ≈ 425 г)"
    assert normalized["aliases"] == ["Фасоль чёрная консервированная (банка 15 oz)"]
    again = normalize_ingredient_document(dict(normalized))
    assert again["name"] == normalized["name"]


def test_validate_bundle_rejects_untranslated_units_editorial_notes_and_empty_description() -> None:
    payload = {
        "ingredients": [_ingredient(source_notes="synthetic demo")],
        "recipes": [
            {
                "id": 1, "title_ru": "Суп", "description": "Описание",
                "steps": [
                    "Разогрейте духовку до 350 °F.",
                    "Переложите в форму вместимостью 2 американские кварты.",
                    "Щепотка корицы редакторски исключена.",
                    "Ориентир источника для электрической сковороды — 350 °F.",
                ],
            },
            {"id": 2, "title_ru": "Каша", "description": " ", "steps": ["Готовьте 10 минут."]},
        ],
    }
    problems = validate_bundle(payload)
    assert any("°F" in problem for problem in problems)
    assert any("кварты" in problem for problem in problems)
    assert any("редакторская ремарка" in problem for problem in problems)
    assert any("ориентир сковороды" in problem for problem in problems)
    assert any("Каша: нет описания" in problem for problem in problems)


def test_bundle_builder_normalizes_steps_and_names(tmp_path: Path) -> None:
    database = tmp_path / "content.db"
    with sqlite3.connect(database) as connection:
        connection.execute("create table recipes (id integer primary key, status text, document_json text)")
        connection.execute("create table ingredients (id integer primary key, document_json text)")
        connection.execute("create table tools (id text primary key, document_json text)")
        connection.execute(
            "insert into ingredients values (?, ?)",
            (1, json.dumps(_ingredient(source_notes="synthetic demo"), ensure_ascii=False)),
        )
        connection.execute(
            "insert into tools values (?, ?)",
            ("stove", json.dumps({"id": "stove", "name": "Плита", "kind": "appliance"})),
        )
        connection.execute(
            "insert into recipes values (?, ?, ?)",
            (1, "approved", json.dumps({
                "id": 1, "title_ru": "Овсянка", "description": "", "metadata": {"meal_types": ["zavtrak"]},
                "steps": [
                    "Разогрейте духовку до 350 °F (около 177 °C).",
                    "Ненормированная щепотка корицы редакторски исключена.",
                ],
            }, ensure_ascii=False)),
        )
        connection.commit()
    payload = bundle(database)
    assert validate_bundle(payload) == []
    recipe = payload["recipes"][0]  # type: ignore[index]
    assert recipe["description"]
    assert recipe["steps"] == ["Разогрейте духовку до 177\u00a0°C."]


def test_bundle_builder_marks_fake_coefficients_and_fixes_water(tmp_path: Path) -> None:
    database = tmp_path / "e2e.db"
    with sqlite3.connect(database) as connection:
        connection.execute("create table recipes (id integer primary key, status text, document_json text)")
        connection.execute("create table ingredients (id integer primary key, document_json text)")
        connection.execute("create table tools (id text primary key, document_json text)")
        connection.execute(
            "insert into ingredients values (?, ?)",
            (80, json.dumps(_ingredient("Вода водопроводная", id=80, unit="ml"), ensure_ascii=False)),
        )
        connection.execute(
            "insert into ingredients values (?, ?)",
            (1, json.dumps(_ingredient(), ensure_ascii=False)),
        )
        connection.commit()
    payload = bundle(database)
    assert validate_bundle(payload) == []
    ingredients = {item["id"]: item for item in payload["ingredients"]}  # type: ignore[index]
    assert ingredients[80]["purchase_policy"] == {"kind": "not_purchased", "reason": "вода из крана"}
    assert "synthetic" in ingredients[1]["source_notes"]
    assert Decimal(str(ingredients[1]["density_g_per_ml"])) == Decimal("1")


def test_normalize_seed_data_marks_temp_database_and_backs_up(tmp_path: Path) -> None:
    """Скрипт нормализации: dry-run ничего не пишет, --apply помечает и делает бэкап."""
    from scripts.normalize_seed_data import apply_changes, pending_changes

    database = tmp_path / "temp.db"
    with sqlite3.connect(database) as connection:
        connection.execute("create table ingredients (id integer primary key, document_json text)")
        connection.execute(
            "insert into ingredients values (?, ?)",
            (1, json.dumps(_ingredient(), ensure_ascii=False)),
        )
        connection.execute(
            "insert into ingredients values (?, ?)",
            (80, json.dumps(_ingredient("Вода водопроводная", id=80, unit="ml"), ensure_ascii=False)),
        )
        connection.commit()
    # backup_db требует полную схему приложения только для restore, не для backup.
    with sqlite3.connect(database) as connection:
        connection.execute("pragma journal_mode=wal")
    changes = pending_changes(database)
    assert [row_id for row_id, _ in changes] == [1, 80]
    # dry-run не меняет БД
    with sqlite3.connect(database) as connection:
        assert "synthetic" not in connection.execute(
            "select document_json from ingredients where id = 1"
        ).fetchone()[0]
    apply_changes(database, changes, tmp_path / "backups")
    assert list((tmp_path / "backups").glob("mp-backup-*.db"))
    with sqlite3.connect(database) as connection:
        documents = dict(connection.execute("select id, document_json from ingredients"))
    assert "synthetic" in json.loads(documents[1])["source_notes"]
    assert json.loads(documents[80])["purchase_policy"] == {
        "kind": "not_purchased", "reason": "вода из крана",
    }
    assert pending_changes(database) == []


def test_repository_bundle_has_no_unmarked_fake_coefficients() -> None:
    payload = json.loads(BUNDLE.read_text(encoding="utf-8"))
    assert validate_bundle(payload) == []
    ingredients = payload["ingredients"]
    water = next(item for item in ingredients if item["name"] == "Вода водопроводная")
    assert water["purchase_policy"] == {"kind": "not_purchased", "reason": "вода из крана"}
    fake = [
        item for item in ingredients
        if str(item.get("density_g_per_ml")) == "1" or str(item.get("grams_per_piece")) == "100"
    ]
    assert fake, "в бандле приёмки ожидаются коэффициенты"
    assert all("synthetic" in (item.get("source_notes") or "") for item in fake)
