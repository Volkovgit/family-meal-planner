"""Тесты ProfileService и parse_wishes (synthetic-фикстуры, офлайн)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.services.contracts import (
    FamilyProfile,
    LocationQuery,
    Member,
    MenuRequest,
    OnHandItem,
    WishExclude,
    WishIngredientMin,
    WishMustServe,
)
from app.services.profile import (
    ProfileService,
    check_home_confirmations,
    parse_wishes,
)


def _profile() -> FamilyProfile:
    return FamilyProfile(
        members=[Member(id="m1", label="Мама", kcal_target=Decimal("1800"))],
        allergen_exclusions=["арахис"],
        excluded_ingredient_ids=[7],
        dislikes=[9],
        diet=None,
        restrictions_answered=True,
        available_tool_ids=["stove", "fridge"],
        tools_answered=True,
        no_repeat_days=5,
        location_query=LocationQuery(address="Москва, Тверская 1"),
        store_id=3,
        loyalty_card_enabled=False,
    )


def _full_request(week_key: str = "2026-W50") -> MenuRequest:
    return MenuRequest(
        week_key=week_key,
        shopping_date=date(2026, 12, 6),
        members=[Member(id="m1", label="Мама", kcal_target=Decimal("1800"))],
        budget_kopecks=500000,
        allergen_exclusions=["арахис"],
        excluded_ingredient_ids=[7],
        dislikes=[9],
        restrictions_answered=True,
        available_tool_ids=["stove"],
        tools_answered=True,
        wishes=[
            WishExclude(ingredient_id=7),
            WishIngredientMin(ingredient_group="рыба", times=2, meal="uzhin"),
        ],
        wishes_freeform="без свинины; рыба 2 раза на ужин",
        on_hand=[
            OnHandItem(
                ingredient_id=11, enough=True, confirmed_for_qty=Decimal("100"), unit="g"
            )
        ],
        location_query=LocationQuery(address="Москва, Тверская 1"),
        store_id=3,
        loyalty_card_enabled=True,
    )


# --------------------------------------------------------------- профиль


def test_profile_roundtrip_and_versions(session: Session) -> None:
    svc = ProfileService(session)
    assert svc.get_profile() is None
    v1 = svc.save_profile(_profile())
    assert v1 == 1
    loaded = svc.get_profile()
    assert loaded == _profile()
    v2 = svc.save_profile(loaded, expected_version=v1)
    assert v2 == 2
    assert svc.get_profile_version() == 2


def test_profile_optimistic_lock(session: Session) -> None:
    svc = ProfileService(session)
    svc.save_profile(_profile())
    with pytest.raises(ValueError, match="конфликт версий"):
        svc.save_profile(_profile(), expected_version=5)


# --------------------------------------------------------- недельные анкеты


def test_new_week_request_from_profile_defaults(session: Session) -> None:
    svc = ProfileService(session)
    svc.save_profile(_profile())
    req = svc.new_week_request("2026-W50", budget_kopecks=500000)
    assert req.week_key == "2026-W50"
    assert req.shopping_date == date(2026, 12, 6)  # воскресенье перед неделей
    assert req.seed == 42
    assert req.on_hand == []  # не копируется между неделями
    assert req.unresolved_wishes == []
    assert [m.id for m in req.members] == ["m1"]
    assert req.restrictions_answered and req.tools_answered
    assert req.available_tool_ids == ["stove", "fridge"]
    assert req.no_repeat_days == 5
    assert req.store_id == 3
    assert req.loyalty_card_enabled is False
    assert req.location_query is not None and req.location_query.address == "Москва, Тверская 1"


def test_new_week_request_requires_profile(session: Session) -> None:
    svc = ProfileService(session)
    with pytest.raises(ValueError, match="профиль"):
        svc.new_week_request("2026-W50", budget_kopecks=500000)


def test_unanswered_profile_blocks_generation(session: Session) -> None:
    svc = ProfileService(session)
    svc.save_profile(
        FamilyProfile(
            members=[Member(id="m1", label="Мама", kcal_target=Decimal("1800"))],
            restrictions_answered=False,
            tools_answered=False,
        )
    )
    req = svc.new_week_request("2026-W50", budget_kopecks=500000)
    problems = req.validate_for_generation()
    assert any("ограничениях" in p for p in problems)
    assert any("инструментах" in p for p in problems)


def test_week_request_full_roundtrip(session: Session) -> None:
    svc = ProfileService(session)
    req = _full_request()
    v1 = svc.save_week_request(req)
    assert v1 == 1
    loaded, version = svc.get_week_request("2026-W50")  # type: ignore[misc]
    assert version == 1
    assert loaded == req  # полный round-trip без потери полей
    assert loaded.wishes_freeform == req.wishes_freeform
    assert loaded.location_query == req.location_query
    assert loaded.on_hand[0].confirmed_for_qty == Decimal("100")


def test_week_request_optimistic_lock_and_missing(session: Session) -> None:
    svc = ProfileService(session)
    assert svc.get_week_request("2026-W50") is None
    svc.save_week_request(_full_request())
    with pytest.raises(ValueError, match="конфликт версий"):
        svc.save_week_request(_full_request(), expected_version=3)


@pytest.mark.parametrize("changes", [
    {"members": [{"id": "child", "label": "Ребёнок", "kcal_target": "1200"}]},
    {"allergen_exclusions": ["milk"], "excluded_ingredient_ids": [11], "diet": "vegan", "dislikes": [12]},
    {"available_tool_ids": [], "tools_answered": False, "restrictions_answered": False, "no_repeat_days": 7},
    {"location_query": {"address": "Новый адрес"}, "store_id": None, "loyalty_card_enabled": True},
])
def test_current_profile_overrides_old_family_not_period_answers(session: Session, changes: dict) -> None:
    service = ProfileService(session)
    profile = _profile()
    service.save_profile(profile)
    old = _full_request()
    service.save_week_request(old)
    updated = FamilyProfile.model_validate({**profile.model_dump(), **changes})
    service.save_profile(updated)
    current = service.with_current_profile(old)
    for field in FamilyProfile.model_fields:
        if field != "schema_version":
            assert getattr(current, field) == getattr(updated, field)
    assert current.budget_kopecks == old.budget_kopecks
    assert current.shopping_date == old.shopping_date
    assert current.wishes == old.wishes and current.on_hand == old.on_hand
    assert service.get_week_request(old.week_key) == (old, 1)


@pytest.mark.parametrize("profile", [None, FamilyProfile()])
def test_current_request_requires_family_in_settings(session: Session, profile: FamilyProfile | None) -> None:
    service = ProfileService(session)
    if profile is not None:
        service.save_profile(profile)
    with pytest.raises(ValueError, match="настройках"):
        service.with_current_profile(_full_request())


def test_generation_cannot_use_legacy_survey_family_without_settings(session: Session) -> None:
    from app.services.planner.service import PlannerService

    service = ProfileService(session)
    request = _full_request()
    service.save_week_request(request)
    result = PlannerService(session).generate_for_week(request.week_key)
    assert result.status == "invalid_request" and result.plan is None and result.draft is None
    assert any("настройках" in reason for reason in result.reasons)
    assert service.get_week_request(request.week_key) == (request, 1)


# ------------------------------------------------------------------ on_hand


def test_on_hand_not_copied_and_confirm_flow(session: Session) -> None:
    svc = ProfileService(session)
    svc.save_profile(_profile())
    req = svc.new_week_request("2026-W50", budget_kopecks=500000)
    svc.save_week_request(req)
    svc.update_on_hand(
        "2026-W50", [OnHandItem(ingredient_id=11, enough=True, unit="g")]
    )
    svc.confirm_on_hand("2026-W50", 11, Decimal("100"))
    loaded, _ = svc.get_week_request("2026-W50")  # type: ignore[misc]

    # подтверждение покрывает потребность 100
    assert check_home_confirmations(loaded, {11: Decimal("100")}) == []
    # потребность выросла до 150 — подтверждение устарело
    assert check_home_confirmations(loaded, {11: Decimal("150")}) == [11]
    # нет подтверждения вовсе
    assert check_home_confirmations(loaded, {12: Decimal("50")}) == [12]

    # новая неделя: on_hand пуст, всё подтверждать заново
    req2 = svc.new_week_request("2026-W51", budget_kopecks=500000)
    assert req2.on_hand == []
    assert check_home_confirmations(req2, {11: Decimal("100")}) == [11]


def test_confirm_unknown_ingredient_rejected(session: Session) -> None:
    svc = ProfileService(session)
    svc.save_week_request(_full_request())
    with pytest.raises(ValueError, match="не отмечен"):
        svc.confirm_on_hand("2026-W50", 999, Decimal("100"))


# ------------------------------------------------------------- parse_wishes


# парсер передаёт форму из текста («без свинины» → «свинины»), морфология — на lookup
_ING = {"свинины": 1, "рыба": 2, "курицы": None}  # курица — неоднозначно
_RECIPES = {"борщ": 10}


def _ing_lookup(name: str) -> int | None:
    return _ING.get(name)


def _recipe_lookup(name: str) -> int | None:
    return _RECIPES.get(name)


def test_parse_wishes_main_forms() -> None:
    wishes, unresolved = parse_wishes(
        "без свинины; рыба 2 раза на ужин; борщ в воскресенье",
        _ing_lookup,
        _recipe_lookup,
    )
    assert unresolved == []
    assert wishes == [
        WishExclude(ingredient_id=1),
        WishIngredientMin(ingredient_group="рыба", times=2, meal="uzhin"),
        WishMustServe(recipe_id=10, day=6, meal="uzhin"),
    ]


def test_parse_wishes_extra_forms() -> None:
    wishes, unresolved = parse_wishes(
        "рыба 3 раза в неделю на обед\nборщ в понедельник на завтрак",
        _ing_lookup,
        _recipe_lookup,
    )
    assert unresolved == []
    assert wishes == [
        WishIngredientMin(ingredient_group="рыба", times=3, meal="obed"),
        WishMustServe(recipe_id=10, day=0, meal="zavtrak"),
    ]


def test_parse_wishes_unresolved_and_ambiguous() -> None:
    wishes, unresolved = parse_wishes(
        "без курицы; сделать вкусно; без тофу",
        _ing_lookup,
        _recipe_lookup,
    )
    assert wishes == []
    # курица неоднозначна, тофу неизвестен — оба в unresolved, ничего не потеряно
    assert unresolved == ["без курицы", "сделать вкусно", "без тофу"]


@pytest.mark.parametrize("quantity", ["NaN", "Infinity", "-Infinity"])
def test_home_confirmation_rejects_nonfinite_quantity(session: Session, quantity: str) -> None:
    service = ProfileService(session)
    service.save_week_request(_full_request())
    with pytest.raises(ValueError, match="положительным"):
        service.confirm_on_hand("2026-W50", 11, Decimal(quantity))
    loaded, _ = service.get_week_request("2026-W50")
    assert loaded.on_hand[0].confirmed_for_qty == Decimal(100)
