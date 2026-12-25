"""P2-03: «Готовить на два дня» — повтор слотов, порции и список покупок."""
from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.session import session_scope
from app.services.contracts import (
    Member,
    MenuDraft,
    MenuEntry,
    MenuEntryIngredient,
    MenuRequest,
    Portion,
    Recipe,
    RecipeIngredient,
    RecipeSnapshot,
    Tool,
)
from app.services.planner.filtering import filter_recipes
from app.services.planner.quick import generate_quick_menu
from app.services.planner.service import PlannerService
from app.services.planner.two_days import (
    REPEATED_MEALS,
    duplicate_two_days,
    repeated_day_slots,
)
from app.services.planner.validate import validate_menu
from app.services.recipes.service import CatalogService
from app.services.shopping.requirements import ingredient_needs, shopping_list_for
from app.web.routes import pages
from tests.factories import (
    make_ingredient,
    make_plan,
    make_recipe,
    make_request,
    nutrients,
)

START = date(2026, 12, 7)
MEMBERS = [
    Member(id="d", label="Даша", kcal_target=Decimal("2000")),
    Member(id="s", label="Саша", kcal_target=Decimal("2600")),
]
MEAL_KCAL = {"zavtrak": "390", "obed": "600", "uzhin": "480"}
_RECIPES_PER_MEAL = 8
Fields = dict[str, str | list[str]]


# ------------------------------------------------------------------ каталоги


def _seed_catalog(session: Session, per_meal: int = _RECIPES_PER_MEAL) -> None:
    catalog = CatalogService(session)
    for tool_id in ("stove", "pot", "oven"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
    recipe_id = 1
    for meal, kcal in MEAL_KCAL.items():
        for _ in range(per_meal):
            ingredient = make_ingredient(
                id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
            )
            catalog.add_ingredient(ingredient)
            catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id))
            recipe_id += 1


def _recipe(recipe_id: int, meal: str, kcal: str, ingredient_id: int) -> Recipe:
    return make_recipe(
        id=recipe_id, title=f"{meal}-{recipe_id}", meal=meal,
        kcal_per_portion=kcal,
        ingredients=[RecipeIngredient(
            ingredient_id=ingredient_id, quantity=Decimal("200"), unit="g",
        )],
        tools=("stove", "pot"),
    )


def _slot_map(entries: list[MenuEntry]) -> dict[tuple[int, str, int], MenuEntry]:
    return {(e.day, e.meal, e.slot_index): e for e in entries}


# --------------------------------------------------------- контракт и логика


def test_request_cook_two_days_default_false_and_round_trip() -> None:
    """P2-03: поле необязательно, дефолт False, схема остаётся v3."""
    base = MenuRequest(
        week_key="2026-W50", shopping_date=date(2026, 12, 6),
        members=[{"id": "m1", "label": "Аня", "kcal_target": 2000}],
    )
    assert base.cook_two_days is False
    assert base.schema_version == 3
    assert base.planned_days() == list(range(7))
    assert base.repeats_previous_day is False

    flagged = base.model_copy(update={"cook_two_days": True})
    restored = MenuRequest.model_validate_json(flagged.model_dump_json())
    assert restored.cook_two_days is True
    assert restored.planned_days() == [0, 2, 4, 6]
    assert restored.repeats_previous_day is True


def test_request_legacy_without_cook_two_days_reads_as_false() -> None:
    legacy = {
        "schema_version": 3, "week_key": "2026-W50", "start_date": "2026-12-07",
        "duration_days": 7, "shopping_date": "2026-12-06",
        "members": [{"id": "m1", "label": "Аня", "kcal_target": 2000}],
    }
    assert MenuRequest.model_validate(legacy).cook_two_days is False


def test_repeated_day_slots_cover_obed_uzhin_and_snacks_not_breakfast() -> None:
    request = make_request(
        cook_two_days=True, no_repeat_days=2, meals_per_day=4, snacks_per_day=1,
        snack_max_kcal=150,
    )
    slots = repeated_day_slots(request)
    # Дни-повторы: 1, 3, 5 (7 дней); завтрак в повтор не входит.
    assert {(1, "zavtrak", 0), (3, "zavtrak", 0), (5, "zavtrak", 0)}.isdisjoint(slots)
    assert (1, "obed", 0) in slots and (1, "uzhin", 0) in slots
    assert (1, "priem", 0) in slots and (1, "perekus", 0) in slots
    assert (1, "perekus", 0) in slots and all(meal in REPEATED_MEALS for _, meal, _ in slots)
    # Без флага повторов нет.
    assert not repeated_day_slots(make_request())


def test_two_days_repeats_day_n_slots_and_not_breakfast() -> None:
    """При флаге обед/ужин дня N+1 повторяют день N; завтрак — свой."""
    request = make_request(cook_two_days=True, no_repeat_days=2)
    recipes = {
        rid: make_recipe(id=rid, title=f"r{rid}", meal=meal, kcal_per_portion=kcal)
        for rid, (meal, kcal) in enumerate(
            [("zavtrak", "450"), ("obed", "600"), ("uzhin", "450")] * 2, start=1,
        )
    }
    recipes_by_id = recipes
    entry_zavtrak = _entry(recipes_by_id[1], 0, "zavtrak", Decimal("1.5"))
    entry_obed = _entry(recipes_by_id[2], 0, "obed", Decimal("1.5"))
    entry_uzhin = _entry(recipes_by_id[3], 0, "uzhin", Decimal("1.5"))
    source_entries = [entry_zavtrak, entry_obed, entry_uzhin]
    outcome = duplicate_two_days(source_entries, request, recipes_by_id, final=True)
    slots = _slot_map(outcome.entries)
    assert outcome.duplicated == 2
    # Обед и ужин дня 1 — те же рецепты, что и дня 0.
    assert slots[(1, "obed", 0)].recipe_id == slots[(0, "obed", 0)].recipe_id
    assert slots[(1, "uzhin", 0)].recipe_id == slots[(0, "uzhin", 0)].recipe_id
    assert slots[(1, "obed", 0)].portions == slots[(0, "obed", 0)].portions
    # Завтрак дня 1 не дублируется.
    assert (1, "zavtrak", 0) not in slots
    # Без флага ничего не меняется.
    plain = make_request(no_repeat_days=2)
    assert duplicate_two_days(source_entries, plain, recipes_by_id, final=True).entries == source_entries


def test_two_days_31_day_layout_repeats_pairs_and_keeps_last_day() -> None:
    """31 день: 15 пар-повторов и полноценный непарный день 30."""
    request = make_request(
        cook_two_days=True, week_key="2026-12-07-P31", duration_days=31, no_repeat_days=2,
    )
    recipe = make_recipe(id=1, title="Обед", meal="obed", kcal_per_portion="600")
    entries: list[MenuEntry] = []
    for day in range(0, 31, 2):
        for meal in ("zavtrak", "obed", "uzhin"):
            entries.append(_entry(recipe, day, meal, Decimal("1.5")))
    for day in range(1, 31, 2):
        entries.append(_entry(recipe, day, "zavtrak", Decimal("1.5")))
    outcome = duplicate_two_days(entries, request, {1: recipe}, final=True)
    slots = _slot_map(outcome.entries)
    assert outcome.duplicated == 30
    assert len(outcome.entries) == 31 * 3
    assert len(slots) == 31 * 3
    for day in range(1, 30, 2):
        for meal in ("obed", "uzhin"):
            assert slots[(day, meal, 0)].recipe_id == slots[(day - 1, meal, 0)].recipe_id
    for meal in ("zavtrak", "obed", "uzhin"):
        assert (30, meal, 0) in slots


def _entry(recipe: Recipe, day: int, meal: str, servings: Decimal) -> MenuEntry:
    scale = servings * 2 / recipe.base_servings  # type: ignore[operator]
    return MenuEntry(
        day=day, meal=meal, slot_index=0, recipe_id=recipe.id, recipe_revision=1,
        recipe_scale=scale, cooked_servings=servings * 2, unused_servings=Decimal(0),
        portions=[
            Portion(member_id="m1", servings=servings, weight_g=Decimal("450"),
                    nutrients=recipe.nutrition.per_portion.scaled(servings)),  # type: ignore[union-attr]
            Portion(member_id="m2", servings=servings, weight_g=Decimal("450"),
                    nutrients=recipe.nutrition.per_portion.scaled(servings)),  # type: ignore[union-attr]
        ],
        ingredients=[
            MenuEntryIngredient(
                ingredient_id=item.ingredient_id,
                quantity=item.quantity * scale, unit=item.unit,
            )
            for item in recipe.ingredients
        ],
        total_min=30, active_min=15,
    )


def test_two_days_with_cook_servings_keeps_daily_portions_and_copy() -> None:
    """cook_servings — мягкое предпочтение: повтор получает порции дня-источника."""
    request = make_request(cook_two_days=True, cook_servings=2, no_repeat_days=2)
    recipe = make_recipe(
        id=2, title="Обед", meal="obed", kcal_per_portion="400",
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="g")],
    )
    source = _entry(recipe, 0, "obed", Decimal("1.5"))
    outcome = duplicate_two_days([source], request, {2: recipe}, final=True)
    slots = _slot_map(outcome.entries)
    updated_source = slots[(0, "obed", 0)]
    copy = slots[(1, "obed", 0)]
    # Норма одного дня не удваивается: 2 участника × 1,5 = 3 порции.
    assert sum(p.servings for p in copy.portions or []) == Decimal("3")
    assert copy.cooked_servings == Decimal("3")
    assert updated_source.portions is not None
    assert sum(p.servings for p in updated_source.portions) == Decimal("3")
    assert updated_source.cooked_servings == Decimal("3")
    # Масштаб копии пересчитан по рецепту: 3 / base 4 = 0,75.
    assert copy.recipe_scale == Decimal("0.75")
    assert copy.ingredients[0].quantity == Decimal("75")
    # КБЖУ порций совпадает у источника и повтора (порции на день одинаковые).
    assert [p.nutrients.kcal for p in copy.portions or []] == [
        p.nutrients.kcal for p in updated_source.portions
    ]
    # Без cook_servings поведение то же (порции каждого дня прежние).
    plain = make_request(cook_two_days=True, no_repeat_days=2)
    plain_copy = _slot_map(duplicate_two_days([source], plain, {2: recipe}, final=True).entries)
    assert sum(p.servings for p in plain_copy[(1, "obed", 0)].portions or []) == Decimal("3")


def test_two_days_shopping_list_merges_quantities_without_doubling() -> None:
    """Список покупок: продукты обоих дней складываются (2 × 300 г), не теряются."""
    request = make_request(cook_two_days=True, no_repeat_days=2)
    recipe = make_recipe(
        id=2, title="Обед", meal="obed", kcal_per_portion="600",
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("100"), unit="g")],
    )
    source = _entry(recipe, 0, "obed", Decimal("1.5"))
    entries = duplicate_two_days([source], request, {2: recipe}, final=True).entries
    # 2 записи физически в entries: день 0 и повтор дня 1; блюдо общее.
    assert len(entries) == 2
    assert {entry.day for entry in entries} == {0, 1}
    assert {entry.recipe_id for entry in entries} == {recipe.id}
    # Обе записи несут одинаковые ингредиенты блюда (не теряются у повтора).
    assert entries[0].ingredients == entries[1].ingredients
    assert entries[0].ingredients[0].quantity > Decimal("0")
    # Суммарная потребность — ровно сумма двух записей (не задвоена).
    quantity = entries[0].ingredients[0].quantity
    needs = ingredient_needs(entries)
    assert len(needs) == 1
    assert needs[0].quantity == quantity + quantity
    # Без флага — одна запись и потребность только её.
    plain_entries = duplicate_two_days([source], make_request(no_repeat_days=2), {2: recipe},
                                       final=True).entries
    assert len(plain_entries) == 1
    assert ingredient_needs(plain_entries)[0].quantity == quantity


def test_validate_accepts_two_days_repeats_and_nothing_without_flag() -> None:
    """Валидатор не ругается на repeat_window при повторении дня N+1."""
    request = make_request(cook_two_days=True, no_repeat_days=3)
    recipe = make_recipe(id=2, title="Обед", meal="obed", kcal_per_portion="600")
    source = _entry(recipe, 0, "obed", Decimal("1.5"))
    entries = duplicate_two_days([source], request, {2: recipe}, final=True).entries
    draft = MenuDraft(
        request_snapshot=request, entries=entries,
        recipe_snapshots=[RecipeSnapshot(recipe=recipe, ingredients={1: make_ingredient()})],
    )
    validation = validate_menu(draft, request)
    codes = {issue.code for issue in validation.issues}
    assert "repeat_window" not in codes
    # Без флага та же копия на день 1 — повтор в окне.
    plain = make_request(no_repeat_days=3)
    draft_plain = MenuDraft(
        request_snapshot=plain,
        entries=[source, source.model_copy(update={"day": 1})],
        recipe_snapshots=[RecipeSnapshot(recipe=recipe, ingredients={1: make_ingredient()})],
    )
    assert any(i.code == "repeat_window" for i in validate_menu(draft_plain, plain).issues)


def test_validate_detects_mismatched_repeat_day() -> None:
    """День-повтор обязан совпадать с днём N: иной рецепт — repeat_mismatch."""
    request = make_request(cook_two_days=True, no_repeat_days=3)
    first = make_recipe(id=2, title="Обед", meal="obed", kcal_per_portion="600")
    other = make_recipe(id=3, title="Другой обед", meal="obed", kcal_per_portion="600")
    source = _entry(first, 0, "obed", Decimal("1.5"))
    mismatched = _entry(other, 1, "obed", Decimal("1.5"))
    draft = MenuDraft(
        request_snapshot=request, entries=[source, mismatched],
        recipe_snapshots=[
            RecipeSnapshot(recipe=first, ingredients={1: make_ingredient()}),
            RecipeSnapshot(recipe=other, ingredients={1: make_ingredient()}),
        ],
    )
    assert any(i.code == "repeat_mismatch" for i in validate_menu(draft, request).issues)


# --------------------------------------------------------------- генерация


def test_quick_menu_with_cook_two_days_repeats_and_ready(session: Session) -> None:
    """Сквозной быстрый поток: флаг повторяет N+1, план готов, валидация ок."""
    _seed_catalog(session)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, cook_two_days=True,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    plan = generation.result.plan
    assert plan.validation.ok
    slots = _slot_map(plan.entries)
    assert len(plan.entries) == 21
    for day in range(0, 6, 2):
        for meal in ("obed", "uzhin"):
            assert slots[(day + 1, meal, 0)].recipe_id == slots[(day, meal, 0)].recipe_id
            assert slots[(day + 1, meal, 0)].portions == slots[(day, meal, 0)].portions
    # Последний (непарный) день периода — полноценный: все приёмы на месте.
    for meal in ("zavtrak", "obed", "uzhin"):
        assert (6, meal, 0) in slots
    assert plan.request_snapshot.cook_two_days is True
    assert generation.result.diagnostics.get("cook_two_days") == "1"
    # Калорийность каждого дня в допуске ±5%.
    for day in range(7):
        for member in MEMBERS:
            total = sum(
                (p.nutrients.kcal for e in plan.entries if e.day == day
                 for p in e.portions or [] if p.member_id == member.id),
                Decimal(0),
            )
            assert abs(total - member.kcal_target) <= member.kcal_target * Decimal("0.05"), day


def test_quick_menu_without_cook_two_days_unchanged(session: Session) -> None:
    """Без флага поведение прежнее: дни не обязаны повторяться."""
    _seed_catalog(session)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    assert generation.result.plan.request_snapshot.cook_two_days is False
    assert "cook_two_days" not in generation.result.diagnostics


def test_quick_menu_two_days_with_cook_servings_repeats_portions(session: Session) -> None:
    """«Готовить на два дня» + cook_servings: повтор несёт те же порции дня N."""
    _seed_catalog(session)
    generation = generate_quick_menu(
        session, members=MEMBERS, excluded_ingredient_ids=[],
        duration_days=7, start_date=START, cook_two_days=True, cook_servings=2,
    )
    assert generation.result.status == "ready", generation.result.reasons
    assert generation.result.plan is not None
    plan = generation.result.plan
    assert plan.validation.ok
    slots = _slot_map(plan.entries)
    assert len(plan.entries) == 21
    for day in range(0, 6, 2):
        for meal in ("obed", "uzhin"):
            source = slots[(day, meal, 0)]
            copy = slots[(day + 1, meal, 0)]
            assert source.portions is not None and copy.portions is not None
            assert sum(p.servings for p in copy.portions) == sum(
                p.servings for p in source.portions
            )
            assert copy.recipe_scale == source.recipe_scale
            assert copy.ingredients == source.ingredients
            assert copy.portions == source.portions


# ---------------------------------------------------------------- веб (/start)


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
        assert http.get("/start").status_code == 200
        yield http


def _factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def _post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"},
                       follow_redirects=False)


def _two_members() -> Fields:
    return {
        "member_id": ["", ""],
        "member_label": ["Даша", "Саша"],
        "member_kcal": ["2000", "2600"],
    }


def _seed_web_catalog(client: TestClient) -> None:
    with session_scope(_factory(client)) as session:
        catalog = CatalogService(session)
        for tool_id in ("stove", "pot", "oven"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="appliance"))
        recipe_id = 1
        for meal, kcal in MEAL_KCAL.items():
            for _ in range(_RECIPES_PER_MEAL):
                ingredient = make_ingredient(
                    id=recipe_id, name=f"Продукт {recipe_id}", composition_reviewed=True,
                )
                catalog.add_ingredient(ingredient)
                catalog.add_recipe(_recipe(recipe_id, meal, kcal, ingredient.id))
                recipe_id += 1


def test_start_page_shows_cook_two_days_checkbox(client: TestClient) -> None:
    response = client.get("/start?mode=advanced")
    assert response.status_code == 200
    assert 'name="cook_two_days"' in response.text
    assert "Готовить на два дня" in response.text
    assert 'name="cook_two_days" value="1" checked' not in response.text


def test_start_saves_cook_two_days_and_plan_repeats(client: TestClient) -> None:
    _seed_web_catalog(client)
    response = _post(client, "/start", {
        **_two_members(), "duration_days": "7", "cook_two_days": "1",
    })
    assert response.status_code == 303, response.text
    plan_id = int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])
    with session_scope(_factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
    assert not isinstance(plan, type(None))
    request = plan.request_snapshot
    assert request.cook_two_days is True
    entries = plan.entries  # type: ignore[union-attr]
    slots = _slot_map(entries)
    assert len(entries) == 21
    for day in range(0, 6, 2):
        for meal in ("obed", "uzhin"):
            assert slots[(day + 1, meal, 0)].recipe_id == slots[(day, meal, 0)].recipe_id
    for meal in ("zavtrak", "obed", "uzhin"):
        assert (6, meal, 0) in slots


def test_start_default_cook_two_days_false(client: TestClient) -> None:
    _seed_web_catalog(client)
    response = _post(client, "/start", {**_two_members(), "duration_days": "7"})
    assert response.status_code == 303, response.text
    plan_id = int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])
    with session_scope(_factory(client)) as session:
        plan = PlannerService(session).get_document(plan_id)
    assert plan.request_snapshot.cook_two_days is False  # type: ignore[union-attr]


# --------------------------------------------------- регрессия общих хелперов


def test_filter_and_needs_do_not_change_for_plain_request() -> None:
    """Без флага ни фильтрация, ни потребности не задействуют P2-03."""
    request = make_request()
    recipes = [make_recipe(id=1, meal="obed"), make_recipe(id=2, meal="uzhin")]
    ingredients = {1: make_ingredient()}
    candidates = filter_recipes(recipes, request, ingredients=ingredients)
    assert candidates.total() == 2
    plan = make_plan()
    shopping = shopping_list_for(plan)
    assert shopping.needs
    _ = nutrients("100")
