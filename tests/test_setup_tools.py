"""`/setup`: чипы только оборудования, инвентарь не сабмитится, проверка набора (E2E-01)."""
from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.session import session_scope
from app.services.contracts import RecipeMetadata
from app.services.profile.service import ProfileService
from app.services.recipes.bundle import CatalogBundle, import_bundle
from app.services.recipes.seed_tools import SEED_TOOL_PRESETS, seed
from app.services.recipes.service import CatalogService
from app.web.routes import pages
from tests.factories import make_ingredient, make_recipe

Fields = dict[str, str | list[str]]


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    values = dict(DEFAULTS)
    for key in ("db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir", "seed_dir",
                "source_checks_dir"):
        values[key] = str(tmp_path / ("web.db" if key == "db_path" else key))
    settings = Settings(values=values)
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    monkeypatch.setattr(pages, "load_settings", lambda: settings)
    monkeypatch.setattr(main, "setup_native_libs", lambda settings: None)
    with TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as http:
        assert http.get("/").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def post(client: TestClient, path: str, data: Fields) -> object:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def _seed_breakfast_only(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        seed(session)
        catalog = CatalogService(session)
        ingredient = catalog.add_ingredient(make_ingredient(id=0, composition_reviewed=True))
        recipe = make_recipe(
            id=0, tools=["oven", "knife", "board"],
            metadata=RecipeMetadata(primary_meal="zavtrak", meal_types=["zavtrak"], total_min=20),
            ingredients=[{"ingredient_id": ingredient.id, "quantity": Decimal(200), "unit": "g"}],
        )
        stored = catalog.add_recipe(recipe)
        catalog.approve_recipe(stored.id)


def _seed_real_bundles(client: TestClient) -> None:
    """Загрузить реальные бандлы рецептов штатным импортом: все approved."""
    seed_dir = Path(__file__).resolve().parents[1] / "data" / "seed"
    names = ("initial_breakfast.json", "initial_breakfast_extra.json", "initial_mains.json")
    with session_scope(factory(client)) as session:
        seed(session)
        for name in names:
            bundle = CatalogBundle.model_validate_json((seed_dir / name).read_text(encoding="utf-8"))
            import_bundle(session, bundle)


def test_setup_renders_equipment_chips_and_inventory_hint(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        seed(session)
    response = client.get("/setup")
    assert response.status_code == 200
    assert "Мерная посуда, нож, доска и другая базовая утварь считаются всегда доступными" in response.text
    # Инвентарь не отдаётся как выбираемый чекбокс — только скрытым полем (disabled).
    assert 'name="available_tool_ids" value="knife" checked' not in response.text
    assert 'value="knife" disabled' in response.text
    assert 'name="available_tool_ids" value="stove"' in response.text


def test_setup_rejects_tool_set_without_recipes_for_meal(client: TestClient) -> None:
    _seed_breakfast_only(client)
    response = post(client, "/setup", {
        "version": "0",
        "member_id": "anna", "member_label": "Анна", "member_kcal": "1800",
        "restrictions_answer": "none", "tools_answer": "specified",
        "available_tool_ids": "stove", "no_repeat_days": "4",
    })
    assert response.status_code == 400
    assert "Этого набора кухонной техники не хватает для завтрака, обеда и ужина" in response.text
    assert "Добавьте в набор: Духовка" in response.text
    assert "добавьте oven" not in response.text
    assert '<p class="field-error" id="err-tools" role="alert">' in response.text
    assert 'id="kitchen-tools" aria-invalid="true" aria-describedby="err-tools"' in response.text
    assert (
        'aria-label="Доступная кухонная техника" aria-invalid="true" aria-describedby="err-tools"'
        in response.text
    )
    assert re.search(r'name="tools_answer" value="specified"[^>]*checked', response.text)
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None


def test_setup_tools_none_keeps_radio_and_explains_missing_equipment(client: TestClient) -> None:
    """«Ничего из перечисленного» → 400 с названиями техники, связанной ошибкой и radio."""
    _seed_breakfast_only(client)
    response = post(client, "/setup", {
        "version": "0",
        "member_id": "anna", "member_label": "Анна", "member_kcal": "1800",
        "restrictions_answer": "none", "tools_answer": "none", "no_repeat_days": "4",
    })
    assert response.status_code == 400
    body = response.text
    assert re.search(r'name="tools_answer" value="none"[^>]*checked', body)
    error = re.search(r'<p class="field-error" id="err-tools" role="alert">(.*?)</p>', body)
    assert error is not None
    assert "для завтрака, обеда и ужина" in error.group(1)
    assert "Духовка" in error.group(1)
    assert "oven" not in error.group(1)
    assert 'id="kitchen-tools" aria-invalid="true" aria-describedby="err-tools"' in body
    assert (
        'aria-label="Доступная кухонная техника" aria-invalid="true" aria-describedby="err-tools"'
        in body
    )
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None


def test_setup_accepts_equipment_that_covers_every_meal(client: TestClient) -> None:
    _seed_breakfast_only(client)
    response = post(client, "/setup", {
        "version": "0",
        "member_id": "anna", "member_label": "Анна", "member_kcal": "1800",
        "restrictions_answer": "none", "tools_answer": "specified",
        "available_tool_ids": ["oven", "stove"], "no_repeat_days": "4",
    })
    # Ровно один рецепт завтрака покрывает только завтрак — обед и ужин пусты.
    assert response.status_code == 400
    assert "Этого набора кухонной техники не хватает для обеда и ужина" in response.text

    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        template = catalog.list_recipes(status="approved")[0]
        for meal, index in (("obed", 1), ("uzhin", 2)):
            recipe = template.model_copy(update={
                "id": 0, "status": "needs_review", "title_ru": f"Блюдо {meal}",
                "source": template.source.model_copy(update={"source_id": f"src-{index}"}),
                "metadata": RecipeMetadata(primary_meal=meal, meal_types=[meal], total_min=20),
            })
            stored = catalog.add_recipe(recipe)
            catalog.approve_recipe(stored.id)
    response = post(client, "/setup", {
        "version": "0",
        "member_id": "anna", "member_label": "Анна", "member_kcal": "1800",
        "restrictions_answer": "none", "tools_answer": "specified",
        "available_tool_ids": ["oven", "stove"], "no_repeat_days": "4",
    })
    assert response.status_code == 303
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert profile.available_tool_ids == ["oven", "stove"]


@pytest.mark.parametrize("preset_name", list(SEED_TOOL_PRESETS))
def test_setup_saves_profile_for_every_seed_preset(
    client: TestClient, preset_name: str,
) -> None:
    """Каждый штатный пресет проходит серверную проверку и сохраняется (E2E-01)."""
    _seed_real_bundles(client)
    preset = SEED_TOOL_PRESETS[preset_name]
    response = post(client, "/setup", {
        "version": "0",
        "member_id": "anna", "member_label": "Анна", "member_kcal": "1800",
        "restrictions_answer": "none", "tools_answer": "specified",
        "available_tool_ids": list(preset), "no_repeat_days": "4",
    })
    assert response.status_code == 303, str(getattr(response, "text", ""))[:400]
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert sorted(profile.available_tool_ids) == sorted(preset)
