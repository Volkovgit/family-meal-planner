"""M0: контракты — валидация, round-trip, инварианты из 02."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.services.contracts import (
    BasketQuote,
    Coordinates,
    FamilyProfile,
    Ingredient,
    Member,
    MenuRequest,
    Nutrients,
    OnHandItem,
    PortionRules,
    PurchasePolicy,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    ScaleRules,
    SourceRef,
    StoreProduct,
)


def make_recipe(**kw) -> Recipe:
    base = dict(
        id=1,
        revision=1,
        status="approved",
        title_ru="Каша овсяная",
        source=SourceRef(name="manual", source_id="m1"),
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("200"), unit="g")],
        tool_ids=["stove", "pot"],
        steps=["Вскипятите молоко из таблицы ингредиентов", "Варите 10 минут"],
        base_servings=Decimal("2"),
        portion_weight_g=Decimal("250"),
        nutrition=RecipeNutrition(
            per_100g=Nutrients(kcal=Decimal("120"), protein_g=Decimal("4"),
                               fat_g=Decimal("3"), carbs_g=Decimal("18")),
            per_portion=Nutrients(kcal=Decimal("300"), protein_g=Decimal("10"),
                                  fat_g=Decimal("7.5"), carbs_g=Decimal("45")),
            precision="manual",
        ),
        metadata=RecipeMetadata(primary_meal="zavtrak", meal_types=["zavtrak"],
                                total_min=20, active_min=10),
        portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("2"), step=Decimal("0.25")),
        scale_rules=ScaleRules(scalable=True, min=Decimal("0.5"), max=Decimal("3")),
    )
    base.update(kw)
    return Recipe(**base)


def test_recipe_approved_complete():
    assert make_recipe().approval_issues() == []


def test_recipe_needs_calories_per_portion():
    r = make_recipe(
        nutrition=RecipeNutrition(
            per_100g=Nutrients(kcal=Decimal("120"), protein_g=Decimal("4"),
                               fat_g=Decimal("3"), carbs_g=Decimal("18")),
            precision="source",
        )
    )
    assert "нужна калорийность на порцию" in r.approval_issues()


def test_recipe_zero_kcal_not_approvable():
    zero = Nutrients(kcal=Decimal("0"), protein_g=Decimal("0"),
                     fat_g=Decimal("0"), carbs_g=Decimal("0"))
    r = make_recipe(
        nutrition=RecipeNutrition(per_100g=zero, per_portion=zero, precision="manual")
    )
    assert any("kcal" in p for p in r.approval_issues())


def test_primary_meal_must_be_in_meal_types():
    with pytest.raises(ValidationError):
        RecipeMetadata(primary_meal="obed", meal_types=["zavtrak"])


def test_extra_fields_forbidden():
    with pytest.raises(ValidationError):
        Ingredient(id=1, name="Мука", unit="g", department="бакалея", surprise=1)


def test_decimal_round_trip_json():
    r = make_recipe()
    data = r.model_dump_json()
    r2 = Recipe.model_validate_json(data)
    assert r2.ingredients[0].quantity == Decimal("200")
    assert r2.nutrition.per_portion is not None
    assert r2.nutrition.per_portion.kcal == Decimal("300")


def test_not_purchased_requires_reason():
    with pytest.raises(ValidationError):
        PurchasePolicy(kind="not_purchased")
    assert PurchasePolicy(kind="not_purchased", reason="вода из крана").reason


def test_portion_rules_min_max():
    with pytest.raises(ValidationError):
        PortionRules(min=Decimal("2"), max=Decimal("1"), step=Decimal("0.5"))


def test_menu_request_defaults_and_split():
    req = MenuRequest(
        week_key="2026-W50",
        shopping_date=date(2026, 12, 6),
        members=[{"id": "m1", "label": "Аня", "kcal_target": 2000}],
        budget_kopecks=700000,
    )
    assert sum(req.meal_split_pct.values()) == 100
    assert req.kcal_tolerance_pct == 5
    assert req.budget_overrun_pct == 15
    problems = req.validate_for_generation()
    assert any("ограничениях" in p for p in problems)
    assert any("инструментах" in p for p in problems)
    assert req.validate_for_pricing()


def test_menu_request_budget_mode_default_and_round_trip():
    """P2-01: режим «эконом» — необязательное поле с дефолтом "any"."""
    base = {
        "week_key": "2026-W50",
        "shopping_date": date(2026, 12, 6),
        "members": [{"id": "m1", "label": "Аня", "kcal_target": 2000}],
    }
    assert MenuRequest(**base).budget_mode == "any"
    economy = MenuRequest(**base, budget_mode="economy")
    assert economy.budget_mode == "economy"
    assert MenuRequest.model_validate_json(economy.model_dump_json()).budget_mode == "economy"
    with pytest.raises(ValidationError):
        MenuRequest(**base, budget_mode="premium")


@pytest.mark.parametrize("version", [1, 2, 3])
def test_menu_request_legacy_without_budget_mode_reads_as_any(version: int):
    """Старые снимки без budget_mode остаются читаемыми (поле не ломает схему)."""
    legacy = {
        "schema_version": version,
        "week_key": "2026-W50",
        "shopping_date": "2026-12-06",
        "members": [{"id": "m1", "label": "Аня", "kcal_target": 2000}],
    }
    if version == 3:
        legacy.update(start_date="2026-12-07", duration_days=7, week_key="2026-W50")
    restored = MenuRequest.model_validate(legacy)
    assert restored.budget_mode == "any"
    assert restored.schema_version == version


def test_menu_request_extended_survey_defaults():
    """P2-02: поля расширенной анкеты необязательны и по умолчанию «как раньше»."""
    req = MenuRequest(
        week_key="2026-W50",
        shopping_date=date(2026, 12, 6),
        members=[{"id": "m1", "label": "Аня", "kcal_target": 2000}],
    )
    assert req.max_total_min is None
    assert req.difficulty is None
    assert req.cook_servings is None
    assert req.exclude_spicy is False
    assert req.prefer_light is False
    assert req.avoid_oven is False
    # Схема не повышена: расширенные поля совместимы с v3.
    assert req.schema_version == 3


def test_menu_request_extended_survey_round_trip():
    """P2-02: новые поля сохраняются в JSON-снимке без потерь."""
    req = MenuRequest(
        week_key="2026-W50",
        shopping_date=date(2026, 12, 6),
        members=[{"id": "m1", "label": "Аня", "kcal_target": 2000}],
        max_total_min=30,
        difficulty="easy",
        cook_servings=4,
        exclude_spicy=True,
        prefer_light=True,
        avoid_oven=True,
    )
    restored = MenuRequest.model_validate_json(req.model_dump_json())
    assert restored.max_total_min == 30
    assert restored.difficulty == "easy"
    assert restored.cook_servings == 4
    assert restored.exclude_spicy is True
    assert restored.prefer_light is True
    assert restored.avoid_oven is True


@pytest.mark.parametrize("version", [1, 2, 3])
def test_menu_request_legacy_without_extended_survey_reads_as_defaults(version: int):
    """Старые v1/v2/v3-снимки без полей P2-02 читаются с дефолтами."""
    legacy = {
        "schema_version": version,
        "week_key": "2026-W50",
        "shopping_date": "2026-12-06",
        "members": [{"id": "m1", "label": "Аня", "kcal_target": 2000}],
    }
    if version == 3:
        legacy.update(start_date="2026-12-07", duration_days=7)
    restored = MenuRequest.model_validate(legacy)
    assert restored.max_total_min is None
    assert restored.difficulty is None
    assert restored.cook_servings is None
    assert restored.exclude_spicy is False
    assert restored.prefer_light is False
    assert restored.avoid_oven is False


@pytest.mark.parametrize("overrides", [
    {"max_total_min": 0},
    {"max_total_min": -5},
    {"max_total_min": 1441},
    {"difficulty": "expert"},
    {"cook_servings": 0},
    {"cook_servings": 51},
])
def test_menu_request_rejects_invalid_extended_survey(overrides):
    """P2-02: некорректные значения расширенной анкеты отклоняются."""
    with pytest.raises(ValidationError):
        MenuRequest(
            week_key="2026-W50", shopping_date=date(2026, 12, 6), budget_kopecks=100000,
            members=[Member(id="1", label="Аня", kcal_target=Decimal(2000))], **overrides,
        )


def test_menu_request_split_must_sum_100():
    with pytest.raises(ValidationError):
        MenuRequest(
            week_key="2026-W50",
            shopping_date=date(2026, 12, 6),
            members=[{"id": "m1", "label": "Аня", "kcal_target": 2000}],
            budget_kopecks=700000,
            meal_split_pct={"zavtrak": 30, "obed": 40, "uzhin": 40},
        )


def test_on_hand_round_trip():
    req = MenuRequest(
        week_key="2026-W50",
        shopping_date=date(2026, 12, 6),
        members=[{"id": "m1", "label": "Аня", "kcal_target": 2000}],
        budget_kopecks=700000,
        on_hand=[OnHandItem(ingredient_id=3, enough=True, confirmed_for_qty=None, unit="g")],
    )
    req2 = MenuRequest.model_validate_json(req.model_dump_json())
    assert req2.on_hand[0].confirmed_for_qty is None


def test_store_product_pack_vs_weighed():
    with pytest.raises(ValidationError):
        StoreProduct(sku="1", name="Молоко", unit="ml", sale_kind="pack")
    p = StoreProduct(sku="1", name="Молоко", unit="ml", sale_kind="pack",
                     pack_qty=Decimal("900"))
    assert p.pack_qty == Decimal("900")
    w = StoreProduct(sku="2", name="Сыр", unit="g", sale_kind="weighed",
                     price_basis_qty=Decimal("1000"), min_qty=Decimal("100"),
                     step_qty=Decimal("50"))
    assert w.step_qty == Decimal("50")


def test_nutrients_scaling():
    n = Nutrients(kcal=Decimal("100"), protein_g=Decimal("10"),
                  fat_g=Decimal("5"), carbs_g=Decimal("12"))
    s = n.scaled(Decimal("1.5"))
    assert s.kcal == Decimal("150")


def test_basket_quote_unknown_total():
    q = BasketQuote(
        budget_kopecks=100000, limit_kopecks=115000,
        budget_status="unknown", total_kopecks=None, known_total_kopecks=5000,
        missing=[7],
    )
    assert q.total_kopecks is None and q.known_total_kopecks == 5000


@pytest.mark.parametrize("version", [0, 2, "1", True, 1.0])
def test_schema_version_rejects_unsupported_or_coerced_versions(version):
    with pytest.raises(ValidationError):
        Ingredient(id=1, name="Мука", unit="g", department="бакалея", schema_version=version)


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "0", "-1"])
def test_member_target_must_be_finite_positive(value):
    with pytest.raises(ValidationError):
        Member(id="m1", label="Аня", kcal_target=Decimal(value))


def test_timestamps_require_offset_and_normalize_to_utc():
    with pytest.raises(ValidationError, match="UTC offset"):
        SourceRef(name="manual", source_id="1", fetched_at=datetime(2026, 12, 1))
    source = SourceRef(
        name="manual", source_id="1",
        fetched_at=datetime(2026, 12, 1, 12, tzinfo=timezone(timedelta(hours=3))),
    )
    assert source.fetched_at == datetime(2026, 12, 1, 9, tzinfo=UTC)
    assert source.fetched_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize("overrides", [
    {"meals": ["obed"]},
    {"meals": ["zavtrak", "obed", "obed"]},
    {"kcal_tolerance_pct": 4},
    {"kcal_tolerance_pct": 5.0},
    {"meal_split_pct": {"obed": 100}},
    {"meal_split_pct": {"zavtrak": -10, "obed": 60, "uzhin": 50}},
    {"on_hand": [
        {"ingredient_id": 1, "unit": "g", "enough": True},
        {"ingredient_id": 1, "unit": "g", "enough": False},
    ]},
])
def test_request_rejects_incomplete_or_conflicting_constraints(overrides):
    with pytest.raises(ValidationError):
        MenuRequest(
            week_key="2026-W50", shopping_date=date(2026, 12, 6), budget_kopecks=100000,
            members=[Member(id="1", label="Аня", kcal_target=Decimal(2000))], **overrides,
        )


def test_duplicate_member_and_ingredient_ids_rejected():
    member = Member(id="1", label="Аня", kcal_target=Decimal(2000))
    with pytest.raises(ValidationError, match="members"):
        FamilyProfile(members=[member, member])
    item = RecipeIngredient(ingredient_id=1, quantity=Decimal(100), unit="g")
    with pytest.raises(ValidationError, match="ingredients"):
        make_recipe(ingredients=[item, item])


@pytest.mark.parametrize(("latitude", "longitude"), [(91, 0), (0, 181), (-91, -181)])
def test_coordinates_reject_out_of_range(latitude, longitude):
    with pytest.raises(ValidationError):
        Coordinates(latitude=Decimal(latitude), longitude=Decimal(longitude))


def test_recipe_time_cannot_have_active_above_total():
    with pytest.raises(ValidationError, match="active_min"):
        RecipeMetadata(total_min=20, active_min=21)


def test_nutrient_consistency_checks_each_nutrient_not_only_calories():
    recipe = make_recipe()
    recipe.nutrition.per_portion.protein_g += Decimal("1")
    assert any("protein_g" in issue for issue in recipe.approval_issues())
    recipe = make_recipe()
    recipe.nutrition.precision = "source"
    recipe.nutrition.per_portion.kcal = Decimal("300.4")
    assert recipe.approval_issues() == []
    recipe.nutrition.per_portion.kcal = Decimal("310")
    assert any("kcal" in issue for issue in recipe.approval_issues())


@pytest.mark.parametrize("step", ["Влейте 200 мл молока", "Добавьте 2 яйца", "Добавьте 1 ст. л. масла"])
def test_absolute_ingredient_quantities_block_approval(step):
    assert any("абсолютное количество" in issue for issue in make_recipe(steps=[step]).approval_issues())


def test_steps_keep_temperature_time_and_relative_quantities():
    assert make_recipe(
        steps=["Добавьте половину муки из таблицы", "Выпекайте 20 минут при 180 °C"],
    ).approval_issues() == []
