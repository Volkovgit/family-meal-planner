"""Пустой каталог отличается от «всё отфильтровано» в сообщении планировщика.

Причина: на пустом пуле рецептов причины исключения всегда пусты, и прежний
текст «причины исключения: нет» вводил в заблуждение (нечего было исключать).
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.services.contracts import Member
from app.services.planner.quick import generate_quick_menu
from app.services.planner.search import generate
from tests.factories import make_ingredient, make_recipe, make_request

START = date(2026, 12, 7)  # понедельник, ключ недели 2026-W50
MEMBERS = [
    Member(id="d", label="Даша", kcal_target=Decimal("2000")),
    Member(id="s", label="Саша", kcal_target=Decimal("2600")),
]


def test_empty_catalog_explains_missing_approved_recipes() -> None:
    result = generate(
        request=make_request(),
        recipes=[],
        ingredients={1: make_ingredient()},
    )

    assert result.status == "no_solution_found"
    message = " ".join(result.reasons)
    assert "В каталоге нет утверждённых рецептов" in message
    assert "причины исключения: нет" not in message


def test_catalog_without_approved_recipes_explains_missing_approved_recipes() -> None:
    draft_only = [
        make_recipe(id=index, meal="zavtrak", status="needs_review")
        for index in range(1, 4)
    ]
    result = generate(
        request=make_request(),
        recipes=draft_only,
        ingredients={1: make_ingredient()},
    )

    assert result.status == "no_solution_found"
    message = " ".join(result.reasons)
    assert "В каталоге нет утверждённых рецептов" in message
    assert "причины исключения: нет" not in message


def test_meal_without_candidates_does_not_claim_no_reasons() -> None:
    # В каталоге есть утверждённые рецепты, но только на обед и ужин.
    lunch_and_dinner = [
        make_recipe(id=index, meal=meal)
        for index, meal in enumerate(["obed", "obed", "uzhin", "uzhin"], start=1)
    ]
    result = generate(
        request=make_request(),
        recipes=lunch_and_dinner,
        ingredients={1: make_ingredient()},
    )

    assert result.status == "no_solution_found"
    message = " ".join(result.reasons)
    assert "на завтрак" in message
    assert "причины исключения: нет" not in message


def test_quick_menu_on_empty_catalog_explains_missing_approved_recipes(
    session: Session,
) -> None:
    generation = generate_quick_menu(
        session,
        members=MEMBERS,
        excluded_ingredient_ids=[],
        duration_days=7,
        start_date=START,
    )

    assert generation.result.status == "no_solution_found"
    assert generation.plan_id is None
    message = " ".join(generation.result.reasons)
    assert "В каталоге нет утверждённых рецептов" in message
    assert "причины исключения: нет" not in message
