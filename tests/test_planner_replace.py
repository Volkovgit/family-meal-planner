"""Замена блюда: ранняя валидация приёма и пересчёт порций (E2E-03, E2E-04).

Сценарии не зависят от поиска меню (`generate`): проверяются только
`replace_entry` и маршрут `/replace`. Это позволяет покрыть почти нерабочую
замену детерминированно, на разных семьях и разных рецептах.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import PlanRow
from app.db.session import session_scope
from app.errors import BadInputError
from app.services.contracts import (
    MEALS,
    FamilyProfile,
    MenuDraft,
    MenuEntry,
    PortionRules,
    Recipe,
    RecipeIngredient,
    ScaleRules,
    Tool,
)
from app.services.planner.portions import choose_portions, portion_grid
from app.services.planner.service import PlannerService
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from tests.factories import make_ingredient, make_recipe


def _seed_catalog(session: Session) -> CatalogService:
    """Один ингредиент и два инструмента — без повторного добавления."""
    catalog = CatalogService(session)
    catalog.add_ingredient(make_ingredient())
    for tool_id in ("stove", "pot"):
        catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="utensil"))
    return catalog


def _add_recipe(session: Session, **kw) -> Recipe:
    catalog = CatalogService(session)
    saved = catalog.add_recipe(make_recipe(**kw))
    return catalog.approve_recipe(saved.id)


def _empty_week(session: Session, week_key: str = "2026-W50") -> int:
    """Сохранённая анкета + черновик со всеми пустыми слотами недели."""
    profiles = ProfileService(session)
    request = profiles.new_week_request(week_key)
    profiles.save_week_request(request)
    _seed_catalog(session)
    entries = [
        MenuEntry(day=day, meal=meal)
        for day in range(request.duration_days) for meal in MEALS
    ]
    return PlannerService(session).save_draft(
        MenuDraft(request_snapshot=request, entries=entries)
    )


def _seed_family(session: Session, members: list[tuple[str, str, str]]) -> None:
    ProfileService(session).save_profile(FamilyProfile(
        members=[
            {"id": member_id, "label": label, "kcal_target": Decimal(kcal)}
            for member_id, label, kcal in members
        ],
        restrictions_answered=True, tools_answered=True,
        available_tool_ids=["stove", "pot"], no_repeat_days=3,
    ))


def _plan_count(session: Session) -> int:
    return int(session.scalar(select(func.count()).select_from(PlanRow)) or 0)


FAMILIES = [
    [("m1", "Аня", "1800"), ("m2", "Борис", "1800")],
    [("m1", "Вера", "2100"), ("m2", "Глеб", "2600"), ("m3", "Дина", "1500")],
    [("only", "Ева", "2000")],
]


def test_replace_portion_fits_new_recipe_rules(session: Session) -> None:
    """Порции исходного блюда не блокируют замену: берутся правила нового."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    draft_id = _empty_week(session)
    # Исходное блюдо с жёсткой сеткой 1.25 — значения, недопустимые у нового.
    original = _add_recipe(session, id=1, meal="zavtrak", portion_rules=PortionRules(
        min=Decimal("1.25"), max=Decimal("1.25"), step=Decimal("0.25"),
    ))
    # Новый завтрак с сеткой 0.5–2 шагом 0.25: 1.25 допустимо, 1.75 — нет.
    replacement = _add_recipe(session, id=2, meal="zavtrak", kcal_per_portion="450")
    planner = PlannerService(session)
    # Заполним слот исходным блюдом (порции 1.75 вне правил нового рецепта).
    first = planner.replace_entry(draft_id, 0, "zavtrak", original.id, {"m1": Decimal("1.25"),
                                                                        "m2": Decimal("1.25")})
    assert first.status in {"ready", "no_solution_found"}, first.reasons
    draft_id = planner.save_draft(first, expected_request_version=1)
    # Замена без ручного ввода порций: целевые 1.25 притягиваются к сетке нового.
    changed = planner.replace_entry(draft_id, 0, "zavtrak", replacement.id,
                                    {"m1": Decimal("1.25"), "m2": Decimal("1.25")})
    assert changed.status != "needs_data", changed.reasons
    assert changed.draft is not None
    entry = next(e for e in changed.draft.entries if e.day == 0 and e.meal == "zavtrak")
    assert entry.recipe_id == replacement.id
    assert all(portion.servings == Decimal("1.25") for portion in entry.portions)
    grid = portion_grid(replacement)
    assert all(portion.servings in grid for portion in entry.portions)


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("meal", MEALS)
@pytest.mark.parametrize("recipe_kcal", ["400", "450", "500"])
def test_replace_compatible_recipe_without_manual_portions(session, family, meal, recipe_kcal):
    """Замена проходит без ручного ввода порций для разных семей и приёмов (E2E-04)."""
    _seed_family(session, family)
    draft_id = _empty_week(session)
    # Рецепт с диапазоном, пригодным для любой семьи: сетка 0.5–3 и масштаб 0.25–3.
    replacement = _add_recipe(
        session, id=10, meal=meal, kcal_per_portion=recipe_kcal,
        portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("3"), step=Decimal("0.25")),
        scale_rules=ScaleRules(scalable=True, min=Decimal("0.25"), max=Decimal("3")),
    )
    planner = PlannerService(session)
    targets = {member_id: Decimal("1.5") for member_id, _, _ in family}
    result = planner.replace_entry(draft_id, 0, meal, replacement.id, targets)
    assert result.status != "needs_data", result.reasons
    assert result.draft is not None, result.reasons
    entry = next(e for e in result.draft.entries if e.day == 0 and e.meal == meal)
    grid = portion_grid(replacement)
    assert entry.recipe_id == replacement.id
    assert all(portion.servings in grid for portion in entry.portions)
    assert {portion.member_id for portion in entry.portions} == {m[0] for m in family}


def test_replace_wrong_meal_rejected_before_revision(session: Session) -> None:
    """Замена на блюдо другого приёма — `BadInputError`, ревизия не создаётся."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    draft_id = _empty_week(session)
    dinner = _add_recipe(session, id=30, meal="uzhin", kcal_per_portion="450")
    planner = PlannerService(session)
    before = _plan_count(session)
    with pytest.raises(BadInputError) as exc:
        planner.replace_entry(draft_id, 0, "zavtrak", dinner.id, {
            "m1": Decimal("1.5"), "m2": Decimal("1.5"),
        })
    assert "не подходит" in exc.value.user_message
    assert "zavtrak" not in exc.value.user_message  # внутренние коды приёма
    assert _plan_count(session) == before


def test_replace_rejects_incomplete_recipe(session: Session) -> None:
    """Рецепт без состава — понятный отказ, без нового черновика."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    draft_id = _empty_week(session)
    # Пустой состав сохраняем в каталог как есть (утверждение его не пропустит).
    body = make_recipe(id=40, meal="zavtrak").model_copy(update={"ingredients": []})
    saved = CatalogService(session).add_recipe(body)
    planner = PlannerService(session)
    before = _plan_count(session)
    with pytest.raises(BadInputError):
        planner.replace_entry(draft_id, 0, "zavtrak", saved.id, {
            "m1": Decimal("1.5"), "m2": Decimal("1.5"),
        })
    assert _plan_count(session) == before


def test_explicit_portion_outside_rules_is_bad_input(session: Session) -> None:
    """Явно введённая порция вне правил нового рецепта отклоняется понятной ошибкой."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    draft_id = _empty_week(session)
    replacement = _add_recipe(session, id=50, meal="zavtrak", kcal_per_portion="450")
    planner = PlannerService(session)
    with pytest.raises(BadInputError) as exc:
        planner.replace_entry(
            draft_id, 0, "zavtrak", replacement.id,
            {"m1": Decimal("1000"), "m2": Decimal("1.5")}, frozenset({"m1", "m2"}),
        )
    assert "порция" in exc.value.user_message.casefold()
    assert "portion_rules" not in exc.value.user_message
    assert "шагом 0,25" in exc.value.user_message


@pytest.mark.parametrize("rules", [
    None,
    PortionRules(min=Decimal("0.5"), max=Decimal("2"), step=Decimal("0.25")),
    PortionRules(min=Decimal("1"), max=Decimal("1"), step=Decimal("1")),
])
def test_choose_portions_deterministic_and_in_rules(session, rules):
    """`choose_portions` детерминирован: одинаковый вход — одинаковые порции."""
    recipe = make_recipe(portion_rules=rules)
    targets = {"m1": Decimal("1.75"), "m2": Decimal("1.1")}
    first = choose_portions(recipe, targets)
    second = choose_portions(recipe, targets)
    assert first == second
    if first is not None and rules is not None:
        # Явная сетка обязательна; без правил допустимы любые положительные порции.
        grid = portion_grid(recipe)
        assert all(value in grid for value in first.values())


def test_choose_portions_returns_none_when_scale_impossible(session) -> None:
    """Если сочетание не укладывается в scale_rules — `None` (нужен ручной выбор)."""
    recipe = make_recipe(
        portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("0.5"), step=Decimal("0.25")),
        scale_rules=ScaleRules(scalable=False, min=Decimal("2"), max=Decimal("2")),
        base_servings=Decimal("4"),
    )
    # Порций максимум 1.0 при базе 4 → масштаб 0.25, целочисленный масштаб 1 вне [2, 2].
    assert choose_portions(recipe, {"m1": Decimal("0.5"), "m2": Decimal("0.5")}) is None


def _week_with(session: Session, **updates) -> int:
    """Анкета с ограничениями семьи и черновик с пустыми слотами (версия 1)."""
    profiles = ProfileService(session)
    request = profiles.new_week_request("2026-W50").model_copy(update=updates)
    profiles.save_week_request(request)
    entries = [
        MenuEntry(day=day, meal=meal)
        for day in range(request.duration_days) for meal in MEALS
    ]
    return PlannerService(session).save_draft(MenuDraft(request_snapshot=request, entries=entries))


def test_replace_rejects_excluded_ingredient_and_creates_no_revision(session: Session) -> None:
    """P0-02: исключённый продукт — `BadInputError`, ревизия не создаётся."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    catalog = _seed_catalog(session)
    ingredient = catalog.list_ingredients()[0].model_copy(update={"name": "Молоко"})
    catalog.update_ingredient(ingredient)
    draft_id = _week_with(session, excluded_ingredient_ids=[ingredient.id])
    replacement = _add_recipe(session, id=81, meal="zavtrak", kcal_per_portion="450")
    planner = PlannerService(session)
    before = _plan_count(session)
    with pytest.raises(BadInputError) as exc:
        planner.replace_entry(draft_id, 0, "zavtrak", replacement.id, {
            "m1": Decimal("1.5"), "m2": Decimal("1.5"),
        })
    assert "исключённый продукт" in exc.value.user_message
    assert "Молоко" in exc.value.user_message
    assert _plan_count(session) == before


def test_replace_rejects_allergen_and_diet_violations(session: Session) -> None:
    """P0-02: аллерген и неподходящая диета отклоняются до ревизии."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    catalog = _seed_catalog(session)
    ingredient = catalog.list_ingredients()[0].model_copy(update={
        "name": "Молоко", "allergens": ["milk"], "composition_reviewed": True,
    })
    catalog.update_ingredient(ingredient)
    replacement = _add_recipe(session, id=82, meal="zavtrak", kcal_per_portion="450")
    planner = PlannerService(session)
    allergen_draft = _week_with(session, allergen_exclusions=["milk"])
    with pytest.raises(BadInputError) as exc:
        planner.replace_entry(allergen_draft, 0, "zavtrak", replacement.id, {
            "m1": Decimal("1.5"), "m2": Decimal("1.5"),
        })
    assert "аллерген" in exc.value.user_message and "молоко" in exc.value.user_message
    diet_draft = _week_with(session, diet="vegan")
    with pytest.raises(BadInputError) as diet_exc:
        planner.replace_entry(diet_draft, 0, "zavtrak", replacement.id, {
            "m1": Decimal("1.5"), "m2": Decimal("1.5"),
        })
    assert "диет" in diet_exc.value.user_message


def test_replace_rejects_recipe_already_in_repeat_window(session: Session) -> None:
    """P0-02: блюдо из окна повторов не ставится повторно без объяснения."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    draft_id = _week_with(session)
    _seed_catalog(session)
    recipe = _add_recipe(session, id=83, meal="zavtrak", kcal_per_portion="450")
    planner = PlannerService(session)
    first = planner.replace_entry(draft_id, 0, "zavtrak", recipe.id, {
        "m1": Decimal("1.5"), "m2": Decimal("1.5"),
    })
    draft_id = planner.save_draft(first, expected_request_version=1)
    before = _plan_count(session)
    with pytest.raises(BadInputError) as exc:
        planner.replace_entry(draft_id, 1, "zavtrak", recipe.id, {
            "m1": Decimal("1.5"), "m2": Decimal("1.5"),
        })
    assert "повтор" in exc.value.user_message.casefold()
    assert _plan_count(session) == before


def test_replace_impossible_scale_explains_allowed_portions(session: Session) -> None:
    """P0-02: несовместимый масштаб — понятный текст с допустимыми порциями/шагом."""
    _seed_family(session, [
        ("m1", "Аня", "1800"), ("m2", "Борис", "1800"), ("m3", "Вера", "1800"),
    ])
    draft_id = _week_with(session)
    _seed_catalog(session)
    recipe = _add_recipe(
        session, id=84, meal="zavtrak", kcal_per_portion="450",
        base_servings=Decimal("2"),
        portion_rules=PortionRules(min=Decimal("1"), max=Decimal("2"), step=Decimal("0.5")),
        scale_rules=ScaleRules(scalable=False, min=Decimal("1"), max=Decimal("1")),
    )
    planner = PlannerService(session)
    result = planner.replace_entry(draft_id, 0, "zavtrak", recipe.id, {
        "m1": Decimal("1"), "m2": Decimal("1"), "m3": Decimal("1"),
    })
    assert result.status == "needs_data"
    reason = " ".join(result.reasons)
    assert "порции 1–2" in reason and "с шагом 0,5" in reason and "масштаб 1" in reason
    assert "portion_rules" not in reason
    assert result.diagnostics["portions_hint"].startswith("допустимо: порции 1–2")


def test_choose_portions_falls_back_to_valid_grid_combination(session) -> None:
    """P0-02: даже если снап к сетке нарушает масштаб, годное сочетание находится."""
    recipe = make_recipe(
        base_servings=Decimal("2"),
        portion_rules=PortionRules(min=Decimal("1"), max=Decimal("2"), step=Decimal("0.5")),
        scale_rules=ScaleRules(scalable=False, min=Decimal("1"), max=Decimal("1")),
    )
    chosen = choose_portions(recipe, {"m1": Decimal("1.5"), "m2": Decimal("1.5")})
    assert chosen == {"m1": Decimal("1"), "m2": Decimal("1")}


def test_replace_uses_new_recipe_scale(session: Session) -> None:
    """Итоговый масштаб записи соответствует правилам нового рецепта."""
    _seed_family(session, [("m1", "Аня", "1800")])
    draft_id = _empty_week(session)
    replacement = _add_recipe(
        session, id=60, meal="obed", kcal_per_portion="600",
        base_servings=Decimal("2"),
        portion_rules=PortionRules(min=Decimal("1"), max=Decimal("3"), step=Decimal("0.5")),
        scale_rules=ScaleRules(scalable=False, min=Decimal("1"), max=Decimal("2")),
    )
    planner = PlannerService(session)
    result = planner.replace_entry(draft_id, 3, "obed", replacement.id, {"m1": Decimal("1.5")})
    assert result.draft is not None
    entry = next(e for e in result.draft.entries if e.day == 3 and e.meal == "obed")
    assert entry.recipe_scale is not None and entry.recipe_scale == entry.recipe_scale.to_integral_value()


def test_replace_ingredient_list_matches_recipe(session: Session) -> None:
    """Ингредиенты новой записи пересчитаны по новому рецепту, а не по исходному."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    draft_id = _empty_week(session)
    replacement = _add_recipe(
        session, id=70, meal="zavtrak", kcal_per_portion="450",
        ingredients=[RecipeIngredient(ingredient_id=1, quantity=Decimal("400"), unit="g")],
    )
    planner = PlannerService(session)
    result = planner.replace_entry(
        draft_id, 0, "zavtrak", replacement.id, {"m1": Decimal("1.0"), "m2": Decimal("1.0")},
    )
    assert result.draft is not None, result.reasons
    entry = next(e for e in result.draft.entries if e.day == 0 and e.meal == "zavtrak")
    assert entry.ingredients[0].quantity == Decimal("400") * entry.recipe_scale


# ---------------------------------------------- P0-03: kcal-допуск и подтверждение


def _full_fixed_menu(session: Session) -> tuple[PlannerService, int]:
    """Полное меню на 7 дней: день = 1.25×(450+600+450) = 1875 ккал при цели 1800 ±5%."""
    _seed_family(session, [("m1", "Аня", "1800"), ("m2", "Борис", "1800")])
    draft_id = _week_with(session)
    _seed_catalog(session)
    planner = PlannerService(session)
    recipes: dict[tuple[str, int], Recipe] = {}
    kcal_by_meal = {"zavtrak": "450", "obed": "600", "uzhin": "450"}
    for offset, meal in enumerate(MEALS):
        for index in range(3):
            recipes[(meal, index)] = _add_recipe(
                session, id=100 + offset * 3 + index + 1, meal=meal,
                kcal_per_portion=kcal_by_meal[meal],
                portion_rules=PortionRules(
                    min=Decimal("1.25"), max=Decimal("1.25"), step=Decimal("0.25"),
                ),
            )
    for day in range(7):
        for meal in MEALS:
            recipe = recipes[(meal, day % 3)]
            result = planner.replace_entry(
                draft_id, day, meal, recipe.id, {"m1": Decimal("1.25"), "m2": Decimal("1.25")},
            )
            draft_id = planner.save_draft(result, expected_request_version=1)
    final = planner.get_result(draft_id)
    assert final.status == "ready", final.reasons
    return planner, draft_id


def test_replace_over_kcal_needs_confirmation_and_explicit_accept(session: Session) -> None:
    """P0-03: замена вне ±5% ккал — подтверждение, отказ не меняет активное меню."""
    planner, draft_id = _full_fixed_menu(session)
    accepted_id = planner.save_plan(planner.get_result(draft_id), expected_request_version=1)
    week = planner.get_metadata(accepted_id)
    assert week["state"] == "accepted"
    # Новый завтрак 550 ккал: день 0 = 1.25×(550+600+450) = 2000 ккал > 1890.
    breakfast = _add_recipe(session, id=200, meal="zavtrak", kcal_per_portion="550")
    changed = planner.replace_entry(
        accepted_id, 0, "zavtrak", breakfast.id, {"m1": Decimal("1.25"), "m2": Decimal("1.25")},
    )
    assert changed.status == "needs_confirmation", changed.reasons
    assert changed.plan is not None
    assert changed.diagnostics["confirmation"] == "kcal"
    assert changed.plan.validation is not None and not changed.plan.validation.ok
    assert [i.code for i in changed.plan.validation.issues] == [
        "kcal_out_of_range", "kcal_out_of_range",
    ]
    assert any("2000 ккал при цели 1800" in reason for reason in changed.reasons)
    replacement_draft = planner.save_draft(changed, expected_request_version=1)
    # Отказ: активное меню прежнее, ревизия не создана.
    with pytest.raises(ValueError, match="подтвержд"):
        planner.save_plan(planner.get_result(replacement_draft))
    active = session.scalar(select(PlanRow).where(PlanRow.is_active == 1))
    assert active is not None and active.id == accepted_id
    assert planner.get_metadata(accepted_id)["state"] == "accepted"
    # Осознанное подтверждение принимает меню с validation.ok=False.
    accepted_replacement = planner.save_plan(
        planner.get_result(replacement_draft), expected_request_version=1, confirm_kcal=True,
    )
    new_plan = planner.get_document(accepted_replacement)
    assert new_plan.provenance.mode == "replacement"
    assert new_plan.validation is not None and not new_plan.validation.ok
    assert planner.get_metadata(accepted_id)["state"] == "superseded"
    assert planner.get_metadata(accepted_replacement)["state"] == "accepted"


def test_generation_still_rejects_kcal_out_of_range(session: Session) -> None:
    """P0-03: обычная генерация (не замена) по-прежнему не принимает kcal_out_of_range."""
    from app.services.planner.service import _as_draft

    planner, draft_id = _full_fixed_menu(session)
    accepted_id = planner.save_plan(planner.get_result(draft_id), expected_request_version=1)
    breakfast = _add_recipe(session, id=201, meal="zavtrak", kcal_per_portion="550")
    changed = planner.replace_entry(
        accepted_id, 0, "zavtrak", breakfast.id, {"m1": Decimal("1.25"), "m2": Decimal("1.25")},
    )
    assert changed.status == "needs_confirmation" and changed.plan is not None
    draft = _as_draft(changed.plan)
    draft.provenance = draft.provenance.model_copy(update={"mode": "search"})
    checked = planner._evaluate(draft)
    assert checked.status == "no_solution_found"
    assert checked.plan is None
    assert any("kcal" in reason or "ккал" in reason for reason in checked.reasons)
    with pytest.raises(ValueError, match="ready"):
        planner.save_plan(checked)


# ---------------------------------------------------------------- маршрут /replace


def _web_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Тестовый HTTP-клиент на временной БД без сети и без GUI-библиотек."""
    from fastapi.testclient import TestClient

    from app import main
    from app.config import DEFAULTS, Settings
    from app.web.routes import pages

    values = dict(DEFAULTS)
    for key in ("db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir", "seed_dir",
                "source_checks_dir"):
        values[key] = str(tmp_path / ("web.db" if key == "db_path" else key))
    settings = Settings(values=values)
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    monkeypatch.setattr(pages, "load_settings", lambda: settings)
    monkeypatch.setattr(main, "setup_native_libs", lambda settings: None)
    return TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


def _read_form(client, path: str, action: str) -> dict[str, str]:
    """Поля формы с заданным action со страницы (скрытые + выбранные по умолчанию)."""
    from html.parser import HTMLParser

    class _Form(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.fields: dict[str, str] = {}
            self.active = False

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            values = dict(attrs)
            if tag == "form" and values.get("action") == action:
                self.active = True
            elif tag == "input" and self.active:
                self.fields[values.get("name", "")] = values.get("value", "") or ""

        def handle_endtag(self, tag: str) -> None:
            if tag == "form":
                self.active = False

    response = client.get(path)
    assert response.status_code == 200, response.text
    reader = _Form()
    reader.feed(response.text)
    return reader.fields


def test_web_replace_wrong_meal_returns_400_without_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E2E-03: несовместимый приём — 400, черновик не создаётся."""
    from urllib.parse import urlencode

    client = _web_client(tmp_path, monkeypatch)
    client.__enter__()
    try:
        assert client.get("/").status_code == 200
        factory = client.app.state.session_factory
        with session_scope(factory) as session:
            profiles = ProfileService(session)
            profiles.save_profile(FamilyProfile(
                members=[{"id": "m1", "label": "Аня", "kcal_target": Decimal("1800")},
                         {"id": "m2", "label": "Борис", "kcal_target": Decimal("1800")}],
                restrictions_answered=True, tools_answered=True,
                available_tool_ids=["stove", "pot"], no_repeat_days=3,
            ))
            request = profiles.new_week_request("2026-W50")
            profiles.save_week_request(request)
            draft_id = PlannerService(session).save_draft(MenuDraft(
                request_snapshot=request,
                entries=[MenuEntry(day=day, meal=meal)
                         for day in range(request.duration_days) for meal in MEALS],
            ))
            _seed_catalog(session)
            dinner = _add_recipe(session, id=31, meal="uzhin", kcal_per_portion="450")
            dinner_id = dinner.id
            before = _plan_count(session)
        form = _read_form(client, f"/preview?id={draft_id}", "/replace")
        form.update({
            "csrf_token": client.cookies.get("mp_csrf", ""),
            "plan_id": str(draft_id), "version": "1", "day": "0", "meal": "zavtrak",
            "recipe_id": str(dinner_id), "servings_m1": "1.5", "servings_m2": "1.5",
        })
        response = client.post(
            "/replace", content=urlencode(form),
            headers={"Content-Type": "application/x-www-form-urlencoded"}, follow_redirects=False,
        )
        assert response.status_code == 400, response.text
        assert "не подходит" in response.text
        assert "zavtrak" not in response.text
        with session_scope(factory) as session:
            assert _plan_count(session) == before
    finally:
        client.close()
