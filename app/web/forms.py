"""Полные формы профиля и снимка недели без неявных ответов."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from starlette.datastructures import FormData

from app.errors import BadInputError, FieldError
from app.services.contracts import FamilyProfile, Ingredient, MenuPeriod, MenuRequest, Recipe, Tool
from app.services.planner.filtering import filter_recipes
from app.services.recipes.service import CatalogService
from app.services.recipes.tags import normalize_tags
from app.services.recipes.tool_kinds import EQUIPMENT, tool_kind

_MEAL_LABELS: dict[str, str] = {"zavtrak": "завтрак", "obed": "обед", "uzhin": "ужин"}


def text(form: FormData, key: str, default: str = "") -> str:
    return str(form.get(key, default)).strip()


def integer(form: FormData, key: str) -> int:
    return int(text(form, key))


def meal_settings_from_form(form: FormData, current: MenuRequest | None = None) -> dict[str, Any]:
    """Разобрать число основных приёмов и перекусы; без новых полей — 3 и 0."""
    raw_meals = text(form, "meals_per_day")
    if raw_meals:
        try:
            meals_per_day = int(raw_meals)
        except ValueError as exc:
            raise BadInputError("Число основных приёмов пищи должно быть целым от 3 до 6") from exc
    else:
        meals_per_day = current.meals_per_day if current is not None else 3
    if "add_snacks" not in form:
        return {
            "meals_per_day": meals_per_day,
            "snacks_per_day": 0,
            "snack_max_kcal": None,
        }
    raw_snacks = text(form, "snacks_per_day")
    if raw_snacks:
        try:
            snacks_per_day = int(raw_snacks)
        except ValueError as exc:
            raise BadInputError("Число перекусов должно быть целым от 1 до 3") from exc
    else:
        snacks_per_day = 1
    raw_kcal = text(form, "snack_max_kcal").replace(",", ".")
    if not raw_kcal:
        raise BadInputError("Укажите лимит калорий одного перекуса на человека (например, 150)")
    try:
        snack_max_kcal = Decimal(raw_kcal)
    except ArithmeticError as exc:
        raise BadInputError("Лимит калорий одного перекуса должен быть числом больше нуля") from exc
    if not snack_max_kcal.is_finite() or snack_max_kcal <= 0:
        raise BadInputError("Лимит калорий одного перекуса должен быть числом больше нуля")
    return {
        "meals_per_day": meals_per_day,
        "snacks_per_day": snacks_per_day,
        "snack_max_kcal": snack_max_kcal,
    }


def split(text_value: str) -> list[str]:
    return [part.strip() for part in text_value.split(",") if part.strip()]


def shared_fields(form: FormData, tools: list[Tool], ingredients: list[Ingredient]) -> dict[str, Any]:
    members = []
    for member_id, label, kcal in zip(
        form.getlist("member_id"), form.getlist("member_label"), form.getlist("member_kcal"), strict=True
    ):
        if not any(str(value).strip() for value in (member_id, label, kcal)):
            continue
        members.append({"id": str(member_id).strip(), "label": str(label).strip(), "kcal_target": str(kcal)})
    if not members or any(not member["id"] or not member["label"] for member in members):
        raise ValueError("Укажите идентификатор, имя и введённую цель каждого участника")
    if len({member["id"] for member in members}) != len(members):
        raise ValueError("Идентификаторы участников должны различаться")
    if any(not Decimal(member["kcal_target"]).is_finite() for member in members):
        raise ValueError("Цели должны быть конечными числами")
    restrictions = text(form, "restrictions_answer")
    tool_answer = text(form, "tools_answer")
    if restrictions not in {"none", "specified"} or tool_answer not in {"none", "specified"}:
        raise ValueError("Нужны явные ответы о питании и инструментах")
    available = [str(value) for value in form.getlist("available_tool_ids")]
    if not set(available).issubset({tool.id for tool in tools}):
        raise ValueError("Неизвестный инструмент: сначала добавьте его в справочник")
    if tool_answer == "none" and available:
        raise ValueError("Ответ «без инструментов» несовместим с выбранными инструментами")
    if tool_answer == "specified" and not available:
        raise ValueError("Выберите инструменты или явно ответьте «ни одного»")
    excluded = [int(str(value)) for value in form.getlist("excluded_ingredient_ids")]
    dislikes = [int(str(value)) for value in form.getlist("dislikes")]
    if not set(excluded + dislikes).issubset({ingredient.id for ingredient in ingredients}):
        raise ValueError("Неизвестный ингредиент")
    allergens = split(text(form, "allergen_exclusions"))
    diet = text(form, "diet") or None
    if restrictions == "none" and (excluded or allergens or diet or dislikes):
        raise ValueError("Выбрано «нет ограничений», но заполнены ограничения или предпочтения")
    address, latitude, longitude = (text(form, key) for key in ("address", "latitude", "longitude"))
    location: dict[str, Any] | None = None
    if address or latitude or longitude:
        location = {"address": address or None, "coordinates": None}
        if latitude or longitude:
            location["coordinates"] = {"latitude": latitude, "longitude": longitude}
    return {
        "members": members,
        "allergen_exclusions": allergens,
        "excluded_ingredient_ids": excluded,
        "dislikes": dislikes,
        "diet": diet,
        "restrictions_answered": True,
        "available_tool_ids": available,
        "tools_answered": True,
        "no_repeat_days": integer(form, "no_repeat_days"),
        "location_query": location,
    }


def profile_from_form(form: FormData, current: FamilyProfile, catalog: CatalogService) -> FamilyProfile:
    payload = current.model_dump()
    payload.update(shared_fields(form, catalog.list_tools(), catalog.list_ingredients()))
    profile = FamilyProfile.model_validate(payload)
    _ensure_tools_cover_meals(profile, catalog.list_recipes(status="approved"))
    return profile


def _ensure_tools_cover_meals(profile: FamilyProfile, approved: list[Recipe]) -> None:
    """Выбранного оборудования должно хватать хотя бы на один рецепт каждого приёма (E2E-01).

    Базовый инвентарь считается доступным всегда, поэтому проверяется только
    оборудование. Если приём без рецептов — сохранять такой набор нельзя:
    генерация меню гарантированно провалится.
    """
    if not approved:
        return
    request = MenuRequest.model_validate({
        "week_key": "2026-W50",
        "shopping_date": date(2026, 12, 7),
        "members": [{"id": "check", "label": "Проверка", "kcal_target": Decimal(2000)}],
        "available_tool_ids": profile.available_tool_ids,
        "restrictions_answered": True,
        "tools_answered": True,
        "meals": ["zavtrak", "obed", "uzhin"],
    })
    candidates = filter_recipes(approved, request)
    empty = [meal for meal in ("zavtrak", "obed", "uzhin") if not candidates.by_meal.get(meal)]
    if not empty:
        return
    approved_by_id = {recipe.id: recipe for recipe in approved}
    selected_ids = set(profile.available_tool_ids)
    unavailable: dict[str, int] = {}
    for item in candidates.excluded:
        if not item.reason.startswith("tool_missing:"):
            continue
        recipe = approved_by_id[item.recipe_id]
        for tool_id in recipe.tool_ids or []:
            if tool_id not in selected_ids and tool_kind(tool_id) == EQUIPMENT:
                unavailable[tool_id] = unavailable.get(tool_id, 0) + 1
    suggestions = ", ".join(
        tool_id for tool_id, _ in sorted(unavailable.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    )
    meals = ", ".join(_MEAL_LABELS[meal] for meal in empty)
    hint = f": добавьте {suggestions}" if suggestions else ""
    raise FieldError(
        f"Этого набора кухонной техники не хватает для {meals}{hint}",
        field="tools",
        anchor="tools",
    )


def week_from_form(form: FormData, current: MenuRequest, catalog: CatalogService) -> MenuRequest:
    """Сохранять только видимый шаг; прежние текстовые условия не переносить."""
    step = integer(form, "step")
    if step not in {1, 2, 3}:
        raise ValueError("Неизвестный шаг создания меню")
    payload = current.model_dump()
    payload.update(
        budget_kopecks=None, store_id=None, wishes=[], manual_wishes=[], wishes_freeform="",
        unresolved_wishes=[], unresolved_wishes_acknowledged=False,
    )
    if step in {1, 2}:
        field = "menu_excluded_ingredient_ids" if step == 1 else "desired_ingredient_ids"
        selected = sorted({int(str(value)) for value in form.getlist(field)})
        if not set(selected).issubset({ingredient.id for ingredient in catalog.list_ingredients()}):
            raise ValueError("Неизвестный ингредиент")
        # «Пропустить» на шаге 2 означает «ничего не менять», а не «стереть» (E2E-10):
        # при skip остаётся ранее сохранённый выбор из current.
        if text(form, "action") != "skip":
            payload[field] = selected
    if step == 3:
        period = MenuPeriod.model_validate({
            "start_date": text(form, "start_date"),
            "duration_days": integer(form, "duration_days"),
        })
        payload.update(period.model_dump(), week_key=period.key)
        payload.update(meal_settings_from_form(form, current))
    return MenuRequest.model_validate(payload)


def recipe_from_form(form: FormData, current: Recipe | None = None) -> Recipe:
    """Простая форма меняет только видимые поля, сохраняя старые сведения."""
    payload: dict[str, Any] = current.model_dump() if current is not None else {}
    ingredients = []
    previous = {item.ingredient_id: item.model_dump() for item in current.ingredients} if current else {}
    for raw_id, quantity, unit in zip(
        form.getlist("ingredient_id"), form.getlist("quantity"), form.getlist("unit"), strict=True,
    ):
        ingredient_id = str(raw_id).strip()
        amount = str(quantity).strip()
        if not ingredient_id and not amount:
            continue
        if not ingredient_id or not amount:
            raise ValueError("Для ингредиента нужны продукт, количество и единица")
        key = int(ingredient_id)
        ingredients.append({
            **previous.get(key, {}), "ingredient_id": key, "quantity": amount, "unit": str(unit),
        })
    nutrition = current.nutrition.model_dump() if current else {}
    per_portion = nutrition.get("per_portion") or {}
    per_portion["kcal"] = text(form, "kcal")
    nutrition["per_portion"] = per_portion
    if current and current.portion_weight_g is not None and nutrition.get("per_100g"):
        nutrition["per_100g"]["kcal"] = Decimal(text(form, "kcal")) * 100 / current.portion_weight_g
    metadata = current.metadata.model_dump() if current else {}
    metadata["total_min"] = text(form, "total_min") or None
    metadata["tags"] = normalize_tags(text(form, "tags"))
    image = current.image.model_dump() if current and current.image is not None else None
    image_url = text(form, "image_url")
    if image_url:
        if not image_url.lower().startswith(("http://", "https://")):
            raise ValueError("Ссылка на фото должна начинаться с http:// или https://")
        image = {**(image or {}), "source_url": image_url}
    payload.update({
        "schema_version": 2,
        "title_ru": text(form, "title_ru"), "description": text(form, "description"),
        "steps": [line.strip() for line in text(form, "steps").splitlines() if line.strip()],
        "ingredients": ingredients, "base_servings": text(form, "base_servings"),
        "nutrition": nutrition, "metadata": metadata, "image": image,
    })
    return Recipe.model_validate(payload)
