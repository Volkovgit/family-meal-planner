"""Веб-поток с настраиваемым числом приёмов пищи и перекусами."""
from __future__ import annotations

from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.session import session_scope
from app.services.contracts import (
    FamilyProfile,
    PortionRules,
    RecipeIngredient,
    ScaleRules,
    Tool,
)
from app.services.planner.service import PlannerService
from app.services.planner.validate import validate_menu
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from tests.factories import make_ingredient, make_recipe
from tests.test_web import fields, preview_id
from tests.test_web_start import client as client
from tests.test_web_start import factory, menu_id, post

Fields = dict[str, str | list[str]]


def _seed_rich_catalog(session: Session) -> None:
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    recipe_id = 1
    for meal in ("zavtrak", "obed", "uzhin"):
        for _ in range(6):
            ingredient = make_ingredient(
                id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
            )
            catalog.add_ingredient(ingredient)
            catalog.add_recipe(make_recipe(
                id=recipe_id,
                title=f"{meal}-{recipe_id}",
                meal=meal,
                kcal_per_portion="500",
                ingredients=[RecipeIngredient(
                    ingredient_id=ingredient.id, quantity=Decimal("100"), unit="g",
                )],
                tools=("stove", "pot"),
                portion_rules=PortionRules(
                    min=Decimal("0.25"), max=Decimal("2"), step=Decimal("0.25"),
                ),
                scale_rules=ScaleRules(
                    scalable=True, min=Decimal("0.0625"), max=Decimal("8"),
                ),
            ))
            recipe_id += 1
    for _ in range(2):
        ingredient = make_ingredient(
            id=recipe_id, name=f"Перекус {recipe_id}", composition_reviewed=True,
        )
        catalog.add_ingredient(ingredient)
        catalog.add_recipe(make_recipe(
            id=recipe_id,
            title=f"Перекус-{recipe_id}",
            meal="perekus",
            kcal_per_portion="200",
            ingredients=[RecipeIngredient(
                ingredient_id=ingredient.id, quantity=Decimal("50"), unit="g",
            )],
            tools=("stove", "pot"),
            base_servings=Decimal("1"),
            portion_rules=PortionRules(
                min=Decimal("0.25"), max=Decimal("1"), step=Decimal("0.25"),
            ),
            scale_rules=ScaleRules(
                scalable=True, min=Decimal("0.0625"), max=Decimal("4"),
            ),
        ))
        recipe_id += 1
    ProfileService(session).save_profile(FamilyProfile(
        members=[
            {"id": "d", "label": "Даша", "kcal_target": Decimal("2000")},
            {"id": "s", "label": "Саша", "kcal_target": Decimal("2600")},
        ],
        restrictions_answered=True,
        tools_answered=True,
        available_tool_ids=["stove", "pot"],
        no_repeat_days=2,
    ))


def _two_members() -> Fields:
    return {
        "member_id": ["d", "s"],
        "member_label": ["Даша", "Саша"],
        "member_kcal": ["2000", "2600"],
    }


def test_start_five_meals_and_snack_generates_expected_slots(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        _seed_rich_catalog(session)
    start_page = client.get("/start?mode=advanced")
    assert start_page.status_code == 200
    assert "data-snack-settings hidden" in start_page.text
    response = post(client, "/start", {
        **_two_members(),
        "duration_days": "7",
        "meals_per_day": "5",
        "add_snacks": "1",
        "snacks_per_day": "1",
        "snack_max_kcal": "150",
    })
    plan_id = menu_id(response)
    page = client.get(f"/menu?id={plan_id}")
    assert page.status_code == 200, page.text
    assert "Дополнительный приём 1" in page.text
    assert "Дополнительный приём 2" in page.text
    assert "Перекус" in page.text
    with session_scope(factory(client)) as session:
        document = PlannerService(session).get_document(plan_id)
        request = document.request_snapshot
        assert request.meals_per_day == 5
        assert request.snacks_per_day == 1
        assert request.snack_max_kcal == Decimal("150")
        assert len(document.entries) == 42
        assert len({(entry.day, entry.meal, entry.slot_index) for entry in document.entries}) == 42
        snacks = [entry for entry in document.entries if entry.meal == "perekus"]
        assert len(snacks) == 7
        assert all(
            portion.nutrients.kcal <= Decimal("150")
            for entry in snacks for portion in entry.portions or []
        )
        if document.kind == "plan":
            assert validate_menu(document, request).ok


def test_survey_step_three_saves_and_generates_five_meals_with_snack(
    client: TestClient,
) -> None:
    with session_scope(factory(client)) as session:
        _seed_rich_catalog(session)
    assert post(client, "/week", {"week_key": "2026-W50"}).status_code == 303
    data = fields(client, "/survey?week=2026-W50&step=3", "/survey/2026-W50")
    data.update(
        meals_per_day="5",
        add_snacks="1",
        snacks_per_day="1",
        snack_max_kcal="150",
        action="generate",
    )
    draft_id = preview_id(post(client, "/survey/2026-W50", data))
    with session_scope(factory(client)) as session:
        document = PlannerService(session).get_document(draft_id)
        request = document.request_snapshot
        assert request.meals_per_day == 5
        assert request.snacks_per_day == 1
        assert request.snack_max_kcal == Decimal("150")
        assert len(document.entries) == 42
        assert len({(entry.day, entry.meal, entry.slot_index) for entry in document.entries}) == 42
        assert sum(entry.meal == "perekus" for entry in document.entries) == 7
    assert "Дополнительный приём 1" in client.get(f"/preview?id={draft_id}").text


def test_start_rejects_snacks_without_calorie_limit(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        _seed_rich_catalog(session)
    response = post(client, "/start", {
        **_two_members(),
        "duration_days": "7",
        "add_snacks": "1",
        "snacks_per_day": "1",
        "snack_max_kcal": "",
    })
    assert response.status_code == 400
    assert "Укажите лимит калорий" in response.text


def test_survey_preserves_meal_settings_when_switching_mode(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        _seed_rich_catalog(session)
    assert post(client, "/week", {"week_key": "2026-W50"}).status_code == 303
    data = fields(client, "/survey?week=2026-W50", "/survey/2026-W50")
    data["action"] = "next"
    assert post(client, "/survey/2026-W50", data).status_code == 303
    step3 = fields(client, "/survey?week=2026-W50&step=3", "/survey/2026-W50")
    assert step3["meals_per_day"] == "3"
    assert "data-snack-settings hidden" in client.get("/survey?week=2026-W50&step=3").text
    step3.update(meals_per_day="4", add_snacks="1", snacks_per_day="2", snack_max_kcal="120",
                 action="save")
    assert post(client, "/survey/2026-W50", step3).status_code == 303
    with session_scope(factory(client)) as session:
        request, _ = ProfileService(session).get_week_request("2026-W50")  # type: ignore[misc]
        assert request.meals_per_day == 4
        assert request.snacks_per_day == 2
        assert request.snack_max_kcal == Decimal("120")
    survey = client.get("/survey?week=2026-W50&step=3")
    assert survey.status_code == 200 and "value=\"120\"" in survey.text
    assert "data-snack-settings hidden" not in survey.text
