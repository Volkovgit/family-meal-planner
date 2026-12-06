"""Тесты CatalogService и filter_recipes (synthetic фикстуры, офлайн)."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.services.contracts import (
    Ingredient,
    Member,
    MenuRequest,
    Nutrients,
    PortionRules,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    ScaleRules,
    SourceRef,
    Tool,
)
from app.services.planner.filtering import filter_recipes
from app.services.recipes.seed_tools import SEED_TOOLS, seed
from app.services.recipes.service import CatalogService

NUT = Nutrients(kcal=Decimal("200"), protein_g=Decimal("10"),
                fat_g=Decimal("8"), carbs_g=Decimal("20"))


def make_ingredient(idx: int = 1, **over: object) -> Ingredient:
    base: dict[str, object] = dict(
        id=idx, name=f"ингредиент-{idx}", unit="g", department="овощи-фрукты",
    )
    base.update(over)
    return Ingredient(**base)


def make_recipe(
    recipe_id: int = 1,
    source_id: str = "r1",
    status: str = "needs_review",
    tool_ids: object = ...,  # ... — значение по умолчанию
    **over: object,
) -> Recipe:
    """Полная карточка, готовая к approve (synthetic)."""
    base: dict[str, object] = dict(
        id=recipe_id,
        revision=1,
        status=status,
        title_ru="Борщ",
        source=SourceRef(name="manual", source_id=source_id, content_hash="h1"),
        ingredients=[
            RecipeIngredient(ingredient_id=1, quantity=Decimal("200"), unit="g")
        ],
        tool_ids=["stove", "pot"] if tool_ids is ... else tool_ids,
        steps=["Налить воду", "Доварить"],
        base_servings=Decimal("4"),
        portion_weight_g=Decimal("300"),
        nutrition=RecipeNutrition(per_100g=NUT, per_portion=NUT.scaled(Decimal(3)),
                                  precision="manual"),
        metadata=RecipeMetadata(primary_meal="obed", meal_types=["obed", "uzhin"],
                                total_min=40),
        portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("2"), step=Decimal("0.5")),
        scale_rules=ScaleRules(scalable=True, min=Decimal("0.5"), max=Decimal("2")),
    )
    base.update(over)
    return Recipe(**base)


def make_request(**over: object) -> MenuRequest:
    base: dict[str, object] = dict(
        week_key="2026-W50",
        shopping_date=date(2026, 12, 6),
        members=[Member(id="m1", label="Участник 1", kcal_target=Decimal("2000"))],
        budget_kopecks=500000,
        available_tool_ids=["stove", "pot", "pan", "knife", "board"],
    )
    base.update(over)
    return MenuRequest(**base)


# ------------------------------------------------------------------ справочники


def test_ingredient_add_update_list(session: Session) -> None:
    svc = CatalogService(session)
    stored = svc.add_ingredient(make_ingredient(1))
    assert stored.id == 1
    updated = svc.update_ingredient(stored.model_copy(update={"name": "свёкла"}))
    assert updated.name == "свёкла"
    listed = svc.list_ingredients()
    assert [i.name for i in listed] == ["свёкла"]
    with pytest.raises(ValueError, match="уже существует"):
        svc.add_ingredient(make_ingredient(1))


def test_tool_add_list_and_seed_idempotent(session: Session) -> None:
    svc = CatalogService(session)
    seed(session)
    seed(session)  # идемпотентно
    tools = svc.list_tools()
    assert len(tools) == len(SEED_TOOLS)
    assert {t.id for t in tools} >= {"oven", "stove", "pot", "pan"}
    with pytest.raises(ValueError, match="уже существует"):
        svc.add_tool(Tool(id="oven", name="Духовка", kind="appliance"))


# ------------------------------------------------------------------- рецепты


def test_recipe_crud_and_approve(session: Session) -> None:
    svc = CatalogService(session)
    svc.add_ingredient(make_ingredient(1))
    seed(session)
    added = svc.add_recipe(make_recipe())
    assert added.id == 1

    got = svc.get_recipe(added.id)
    assert got.title_ru == "Борщ"

    approved = svc.approve_recipe(added.id)
    assert approved.status == "approved"

    # update повышает revision; approved с проблемами падает в needs_review
    broken = approved.model_copy(update={"base_servings": None})
    updated = svc.update_recipe(broken)
    assert updated.revision == 2
    assert updated.status == "needs_review"

    hidden = svc.hide_recipe(added.id)
    assert hidden.status == "hidden"
    assert not hasattr(svc, "delete_recipe")


def test_approve_blocked_by_missing_nutrition_form(session: Session) -> None:
    svc = CatalogService(session)
    recipe = make_recipe(nutrition=RecipeNutrition(per_100g=NUT, precision="source"))
    added = svc.add_recipe(recipe)
    with pytest.raises(ValueError, match="калорийность на порцию"):
        svc.approve_recipe(added.id)


def test_stats_quota_no_double_count(session: Session) -> None:
    svc = CatalogService(session)
    # meal_types из двух приёмов, но квота считается только по primary_meal
    seed(session)
    svc.add_ingredient(make_ingredient(1))
    svc.add_recipe(make_recipe(status="approved"))
    svc.add_recipe(make_recipe(recipe_id=2, source_id="r2", status="approved",
                               metadata=RecipeMetadata(
                                   primary_meal="uzhin", meal_types=["uzhin"], total_min=40)))
    svc.add_recipe(make_recipe(recipe_id=3, source_id="r3", status="needs_review"))
    stats = svc.stats()
    assert stats["approved_by_meal"] == {"zavtrak": 0, "obed": 1, "uzhin": 1}
    assert stats["needs_review"] == 1
    deficit = stats["deficit"]
    assert isinstance(deficit, dict)
    assert deficit["obed"] == 19 and deficit["zavtrak"] == 20


def test_needs_review_queue(session: Session) -> None:
    svc = CatalogService(session)
    svc.add_recipe(make_recipe(issues=["ингредиент не сопоставлен: соль"]))
    queue = svc.needs_review_queue()
    assert len(queue) == 1
    assert queue[0].issues == ["ингредиент не сопоставлен: соль"]


# ------------------------------------------------------------------- фильтр


def _approved(**over: object) -> Recipe:
    return make_recipe(status="approved", **over)  # type: ignore[arg-type]


def test_filter_keeps_matching_recipe() -> None:
    result = filter_recipes([_approved()], make_request())
    assert result.total() == 2  # obed + uzhin из request.meals
    assert result.excluded == []


def test_filter_tool_missing_oven() -> None:
    recipe = _approved(tool_ids=["oven", "baking_dish"])
    result = filter_recipes([recipe], make_request())
    assert result.total() == 0
    assert result.excluded[0].reason == "tool_missing:oven"


def test_filter_allergen_excluded_ingredient_diet() -> None:
    req = make_request(allergen_exclusions=["gluten"], excluded_ingredient_ids=[1],
                       diet="vegan")
    by_allergen = filter_recipes(
        [_approved(metadata=RecipeMetadata(primary_meal="obed", meal_types=["obed"],
                                           total_min=40, allergens=["gluten"]))], req)
    assert by_allergen.excluded[0].reason == "allergen:gluten"

    by_ing = filter_recipes([_approved()], req)
    assert by_ing.excluded[0].reason == "excluded_ingredient:1"

    by_diet = filter_recipes([_approved()], make_request(diet="vegan"))
    assert by_diet.excluded[0].reason == "diet:vegan"

    ok_diet = filter_recipes(
        [_approved(metadata=RecipeMetadata(primary_meal="obed", meal_types=["obed"],
                                           total_min=40, diet_tags=["vegan"]))],
        make_request(diet="vegan"),
        {1: make_ingredient(1, composition_reviewed=True)})
    assert ok_diet.total() == 1


def test_filter_incomplete_and_not_approved() -> None:
    incomplete = _approved(steps=[])
    assert filter_recipes([incomplete], make_request()).excluded[0].reason == "incomplete"

    draft = make_recipe(status="needs_review")
    assert filter_recipes([draft], make_request()).excluded[0].reason == "not_approved"


@pytest.mark.parametrize("minutes", [None, 600])
def test_filter_keeps_long_or_unknown_cooking_time(minutes) -> None:
    recipe = _approved(metadata=RecipeMetadata(
        primary_meal="obed", meal_types=["obed"], total_min=minutes, active_min=minutes,
    ))
    result = filter_recipes([recipe], make_request())
    assert result.by_meal["obed"] == [recipe]
    assert result.excluded == []




def test_unknown_references_block_recipe_approval(session: Session) -> None:
    service = CatalogService(session)
    stored = service.add_recipe(make_recipe())
    with pytest.raises(ValueError, match="ingredient_id:1"):
        service.approve_recipe(stored.id)
    service.add_ingredient(make_ingredient(1))
    with pytest.raises(ValueError, match="tool_id:stove"):
        service.approve_recipe(stored.id)


def test_unknown_composition_not_safe_under_hard_restrictions() -> None:
    recipe = _approved()
    result = filter_recipes(
        [recipe], make_request(allergen_exclusions=["milk"]), {1: make_ingredient(1)},
    )
    assert result.excluded[0].reason == "composition_unknown:1"
    checked = make_ingredient(1, composition_reviewed=True, allergens=["milk"])
    result = filter_recipes(
        [recipe], make_request(allergen_exclusions=["milk"]), {1: checked},
    )
    assert result.excluded[0].reason == "allergen:milk"


def test_demo_recipes_do_not_close_real_catalog_quota(session: Session) -> None:
    service = CatalogService(session)
    seed(session)
    service.add_ingredient(make_ingredient(1))
    service.add_recipe(make_recipe(status="approved", source_id="demo-1"))
    service.add_recipe(make_recipe(status="approved", source_id="real-1"))
    stats = service.stats()
    assert stats["approved_by_meal"] == {"zavtrak": 0, "obed": 1, "uzhin": 0}
    assert stats["synthetic_by_meal"] == {"zavtrak": 0, "obed": 1, "uzhin": 0}
    assert stats["deficit"] == {"zavtrak": 20, "obed": 19, "uzhin": 20}


@pytest.mark.parametrize(("source_name", "source_id", "notes"), [
    ("manual", "demo-1", None),
    ("manual", "DeMo-1", None),
    ("demo", "sample-1", None),
    ("SyNtHeTiC", "sample-1", None),
    ("manual", "sample-1", "synthetic demo"),
    ("manual", "sample-1", "Synthetic nutrition"),
])
def test_demo_provenance_consistently_excluded_from_filter_and_real_quota(
    session: Session, source_name: str, source_id: str, notes: str | None,
) -> None:
    service = CatalogService(session)
    seed(session)
    service.add_ingredient(make_ingredient(1))
    demo = service.add_recipe(make_recipe(
        status="approved",
        source=SourceRef(name=source_name, source_id=source_id),
        nutrition=RecipeNutrition(
            per_100g=NUT, per_portion=NUT.scaled(Decimal(3)),
            precision="manual", source_notes=notes,
        ),
    ))
    real = service.add_recipe(make_recipe(status="approved", source_id="real-1"))
    assert demo.status == "approved"
    assert demo.approval_issues() == []
    assert demo.is_demo and not real.is_demo
    candidates = filter_recipes(service.list_recipes(status="approved"), make_request())
    assert candidates.by_meal == {"obed": [real], "uzhin": [real]}
    assert [(item.recipe_id, item.reason) for item in candidates.excluded] == [
        (demo.id, "demo_recipe"),
    ]
    stats = service.stats()
    assert stats["approved_by_meal"] == {"zavtrak": 0, "obed": 1, "uzhin": 0}
    assert stats["synthetic_by_meal"] == {"zavtrak": 0, "obed": 1, "uzhin": 0}


# ------------------------------------------------- E2E-07: пустые имена


def test_empty_ingredient_name_rejected_with_russian_message(session: Session) -> None:
    from app.errors import BadInputError

    service = CatalogService(session)
    with pytest.raises(BadInputError, match="Укажите название продукта"):
        service.add_ingredient(make_ingredient(1, name="   "))
    assert service.list_ingredients() == []


def test_empty_department_becomes_default(session: Session) -> None:
    service = CatalogService(session)
    stored = service.add_ingredient(make_ingredient(1, department="  "))
    assert stored.department == "прочее"


def test_duplicate_ingredient_name_is_bad_input_not_conflict(session: Session) -> None:
    from app.errors import BadInputError

    service = CatalogService(session)
    service.add_ingredient(make_ingredient(1, name="Свёкла"))
    with pytest.raises(BadInputError, match="уже есть в каталоге"):
        service.add_ingredient(make_ingredient(2, name="свёкла"))


def test_empty_recipe_title_rejected(session: Session) -> None:
    from app.errors import BadInputError

    service = CatalogService(session)
    service.add_ingredient(make_ingredient(1))
    seed(session)
    with pytest.raises(BadInputError, match="Укажите название рецепта"):
        service.add_recipe(make_recipe(title_ru="   "))


def test_zero_portion_kcal_rejected_on_save(session: Session) -> None:
    from app.errors import BadInputError

    service = CatalogService(session)
    service.add_ingredient(make_ingredient(1))
    seed(session)
    with pytest.raises(BadInputError, match="больше нуля"):
        service.add_recipe(make_recipe(
            nutrition=RecipeNutrition(per_portion=Nutrients(kcal=Decimal("0")), precision="manual"),
        ))


def test_empty_tool_name_rejected(session: Session) -> None:
    from app.errors import BadInputError

    service = CatalogService(session)
    with pytest.raises(BadInputError, match="Укажите название инструмента"):
        service.add_tool(Tool(id="grill", name="   ", kind="utensil"))
