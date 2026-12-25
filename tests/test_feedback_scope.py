"""Scoped-оценки: независимые слоты, перекрытие any, контракты запроса."""
from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db.models import RecipeFeedbackRow
from app.services.contracts import MenuRequest
from app.services.feedback import FeedbackService
from app.services.planner.search import _build_ctxs
from app.services.recipes.service import CatalogService
from tests.factories import make_ingredient, make_recipe, make_request


def _recipes(session: Session) -> tuple[int, int]:
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    first = catalog.add_recipe(make_recipe(id=1, tools=None))
    second = catalog.add_recipe(make_recipe(id=2, title="Омлет", tools=None))
    return first.id, second.id


def test_scoped_verdicts_are_independent_and_slot_overrides_any(session: Session) -> None:
    first_id, second_id = _recipes(session)
    service = FeedbackService(session)
    service.set_verdict("s", first_id, "like")
    service.set_verdict("s", first_id, "dislike", meal_slot="obed")
    service.set_verdict("s", second_id, "dislike", meal_slot="perekus")

    assert service.scoped_verdicts("s") == {
        (first_id, "any"): "like",
        (first_id, "obed"): "dislike",
        (second_id, "perekus"): "dislike",
    }
    assert service.verdicts("s") == {first_id: "like"}
    assert service.effective_verdicts("s", "zavtrak") == {first_id: "like"}
    assert service.effective_verdicts("s", "obed") == {first_id: "dislike"}
    assert service.effective_verdicts("s", "perekus") == {
        first_id: "like", second_id: "dislike",
    }


def test_reset_removes_every_scope(session: Session) -> None:
    first_id, _ = _recipes(session)
    service = FeedbackService(session)
    service.set_verdict("s", first_id, "like")
    service.set_verdict("s", first_id, "dislike", meal_slot="perekus")

    assert service.reset("s") == 2
    assert service.scoped_verdicts("s") == {}
    assert service.verdicts("s") == {}


def test_menu_request_validates_slot_keys_and_positive_ids() -> None:
    request = make_request(
        liked_recipe_ids_by_slot={"zavtrak": [2, 3]},
        disliked_recipe_ids_by_slot={"perekus": [4]},
    )
    assert request.liked_recipe_ids_by_slot == {"zavtrak": [2, 3]}
    assert request.disliked_recipe_ids_by_slot == {"perekus": [4]}

    with pytest.raises(ValidationError):
        make_request(liked_recipe_ids_by_slot={"brunch": [1]})  # type: ignore[dict-item]
    with pytest.raises(ValidationError):
        make_request(disliked_recipe_ids_by_slot={"obed": [0]})


def test_scoped_like_boosts_only_its_meal() -> None:
    recipe = make_recipe(id=1, tools=None)
    request = make_request(liked_recipe_ids_by_slot={"zavtrak": [1]})

    breakfast = _build_ctxs([recipe], request, "zavtrak")
    dinner = _build_ctxs([recipe], request, "uzhin")

    assert breakfast[0].static_score > dinner[0].static_score


def test_empty_by_slot_keeps_legacy_like_for_every_meal() -> None:
    recipe = make_recipe(id=1, tools=None)
    request = make_request(liked_recipe_ids=[1])

    breakfast = _build_ctxs([recipe], request, "zavtrak")
    dinner = _build_ctxs([recipe], request, "uzhin")

    assert breakfast[0].static_score == dinner[0].static_score
    assert breakfast[0].static_score > _build_ctxs(
        [recipe], make_request(), "zavtrak",
    )[0].static_score


def test_menu_request_keeps_legacy_defaults_for_old_documents() -> None:
    payload = make_request().model_dump(mode="json")
    payload.pop("liked_recipe_ids_by_slot")
    payload.pop("disliked_recipe_ids_by_slot")
    request = MenuRequest.model_validate(payload)
    assert request.liked_recipe_ids_by_slot == {}
    assert request.disliked_recipe_ids_by_slot == {}


def test_aggregate_verdicts_latest_wins_and_effective_slots_stay_independent(session: Session) -> None:
    first_id, _ = _recipes(session)
    service = FeedbackService(session)
    service.set_verdict("s", first_id, "like", meal_slot="zavtrak")
    service.set_verdict("s", first_id, "dislike")
    zavtrak = session.get(RecipeFeedbackRow, ("s", first_id, "zavtrak"))
    any_row = session.get(RecipeFeedbackRow, ("s", first_id, "any"))
    assert zavtrak is not None and any_row is not None
    any_row.updated_at = "2026-01-01T10:00:00+00:00"
    zavtrak.updated_at = "2026-01-01T11:00:00+00:00"
    session.flush()

    assert service.aggregate_verdicts("s") == {first_id: "like"}
    assert service.effective_verdicts("s", "zavtrak") == {first_id: "like"}
    assert service.effective_verdicts("s", "obed") == {first_id: "dislike"}
    assert service.verdicts("s") == {first_id: "dislike"}

    any_row.updated_at = "2026-01-01T12:00:00+00:00"
    session.flush()
    assert service.aggregate_verdicts("s") == {first_id: "dislike"}
    assert service.effective_verdicts("s", "zavtrak") == {first_id: "like"}


def test_remove_verdict_removes_one_scope_or_all_scopes_of_recipe(session: Session) -> None:
    first_id, second_id = _recipes(session)
    service = FeedbackService(session)
    service.set_verdict("s", first_id, "like")
    service.set_verdict("s", first_id, "dislike", meal_slot="obed")
    service.set_verdict("s", second_id, "like", meal_slot="zavtrak")

    assert service.remove_verdict("s", first_id, "obed") is True
    assert service.scoped_verdicts("s") == {
        (first_id, "any"): "like",
        (second_id, "zavtrak"): "like",
    }
    assert service.remove_verdict("s", first_id, "obed") is False

    assert service.remove_verdict("s", first_id) is True
    assert service.scoped_verdicts("s") == {(second_id, "zavtrak"): "like"}
    assert service.aggregate_verdicts("s") == {second_id: "like"}
    assert service.remove_verdict("s", first_id) is False
