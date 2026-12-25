"""Полные формы профиля и снимка недели без неявных ответов."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, NoReturn

from pydantic import ValidationError
from starlette.datastructures import FormData

from app.errors import FieldError
from app.services.contracts import (
    Coordinates,
    FamilyProfile,
    Ingredient,
    MenuPeriod,
    MenuRequest,
    Recipe,
    Tool,
)
from app.services.planner.filtering import filter_recipes
from app.services.recipes.service import CatalogService
from app.services.recipes.tags import normalize_tags
from app.services.recipes.tool_kinds import EQUIPMENT, tool_kind
from app.web.form_validation import (
    ALLERGENS_MAX_LEN,
    DIET_MAX_LEN,
    KCAL_MESSAGE,
    LABEL_MESSAGE,
    LATITUDE_MESSAGE,
    LONGITUDE_MESSAGE,
    MEALS_PER_DAY_MAX,
    MEALS_PER_DAY_MESSAGE,
    MEALS_PER_DAY_MIN,
    MEMBERS_MESSAGE,
    NO_REPEAT_MESSAGE,
    SNACK_KCAL_MAX,
    SNACK_KCAL_MESSAGE,
    SNACK_KCAL_MIN,
    SNACK_LIMIT_MISSING_MESSAGE,
    SNACKS_PER_DAY_MAX,
    SNACKS_PER_DAY_MESSAGE,
    SNACKS_PER_DAY_MIN,
    ValidationIssue,
    label_error,
    parse_kcal,
    validate_allergens_len,
    validate_diet_len,
    validate_location,
    validate_members,
    validate_no_repeat,
)

_MEAL_LABELS_GENITIVE: dict[str, str] = {"zavtrak": "завтрака", "obed": "обеда", "uzhin": "ужина"}

# Имена полей формы, к которым привязываются ошибки `FieldError` (P0-04).
_PROFILE_FIELDS: tuple[str, ...] = (
    "members",
    "member_label",
    "member_kcal",
    "restrictions_answer",
    "tools_answer",
    "available_tool_ids",
    "excluded_ingredient_ids",
    "dislikes",
    "allergen_exclusions",
    "diet",
    "no_repeat_days",
    "latitude",
    "longitude",
    "address",
)


def text(form: FormData, key: str, default: str = "") -> str:
    return str(form.get(key, default)).strip()


def integer(form: FormData, key: str) -> int:
    return int(text(form, key))


def _form_error(message: str, field: str, anchor: str) -> NoReturn:
    """Ошибка валидации формы с привязкой к полю (P0-04)."""
    raise FieldError(message, field=field, anchor=anchor)


def _member_form_errors(form: FormData) -> dict[str, str] | None:
    """Проверить участников `/setup` по строкам и вернуть ошибки для шаблона.

    `profile_fields.html` показывает сообщения у первой строки (`member_label`,
    `member_kcal`), поэтому ошибки сводятся к паре полей формы.
    """
    try:
        validate_members(form)
    except ValidationIssue as exc:
        return _member_errors_from_issue(exc)
    return None


def _member_errors_from_issue(exc: ValidationIssue) -> dict[str, str]:
    """Ключи `member_label:N` → `member_label`, `member_kcal:N` → `member_kcal`."""
    result: dict[str, str] = {}
    for key, message in exc.field_errors.items():
        if key.startswith("member_label"):
            result["member_label"] = message
        elif key.startswith("member_kcal"):
            result["member_kcal"] = message
    return result


def member_label_errors(form: FormData) -> list[str | None] | None:
    """Ошибки участников по индексам строк (`None` — строка корректна).

    Возвращает `None`, если форма не содержит `member_*` (например, `/setup`
    без строк участников). `profile_fields.html` использует список для показа
    сообщений у каждой строки, а не только у первой.
    """
    if not any(name in form for name in ("member_id", "member_label", "member_kcal")):
        return None
    ids = form.getlist("member_id")
    labels = form.getlist("member_label")
    kcals = form.getlist("member_kcal")
    count = max(len(ids), len(labels), len(kcals))
    result: list[str | None] = []
    for index in range(count):
        label = str(labels[index]).strip() if index < len(labels) else ""
        kcal = str(kcals[index]).strip() if index < len(kcals) else ""
        member_id = str(ids[index]).strip() if index < len(ids) else ""
        if not any((member_id, label, kcal)):
            result.append(None)
            continue
        error = label_error(label)
        if error is None:
            _, kcal_error = parse_kcal(kcal)
            error = kcal_error
        result.append(error)
    return result


def _validation_issue_error(exc: ValidationIssue) -> FieldError:
    """`ValidationIssue` общих правил → `FieldError` с ключами полей шаблона.

    Участники сводятся к `member_label`/`member_kcal` (у `/setup` сообщения
    выводятся у строки); остальные поля — как есть.
    """
    errors = _member_errors_from_issue(exc) if any(
        key.startswith("member") for key in exc.field_errors
    ) else dict(exc.field_errors)
    field = "member_label" if errors.get("member_label") else exc.field
    return FieldError(
        exc.message,
        field=field,
        anchor=exc.anchor or _anchor_for(field or ""),
        field_errors=errors or None,
    )


def meal_settings_from_form(form: FormData, current: MenuRequest | None = None) -> dict[str, Any]:
    """Разобрать число основных приёмов и перекусы; без новых полей — 3 и 0.

    Поддерживаются оба формата: расширенная анкета (`meals_per_day`,
    чекбокс `add_snacks` + `snack_max_kcal`) и прежний простой выбор
    `snacks_per_day` 0–3 без явного лимита калорий.
    """
    raw_meals = text(form, "meals_per_day")
    simple_legacy = (
        "add_snacks" not in form
        and "meals_per_day" not in form
        and "snack_max_kcal" not in form
    )
    if raw_meals:
        try:
            meals_per_day = int(raw_meals)
        except ValueError:
            _form_error(MEALS_PER_DAY_MESSAGE, "meals_per_day", "meal-settings")
        if meals_per_day < MEALS_PER_DAY_MIN or meals_per_day > MEALS_PER_DAY_MAX:
            _form_error(MEALS_PER_DAY_MESSAGE, "meals_per_day", "meal-settings")
    else:
        meals_per_day = current.meals_per_day if current is not None else 3
    if simple_legacy:
        raw = text(form, "snacks_per_day") or "0"
        try:
            snacks = int(raw)
        except ValueError:
            raise FieldError(
                "Перекусов в день: выберите от 0 до 3",
                field="snacks_per_day", anchor="meal-settings",
            ) from None
        if snacks < 0 or snacks > 3:
            raise FieldError(
                "Перекусов в день: выберите от 0 до 3",
                field="snacks_per_day", anchor="meal-settings",
            )
        return {
            "meals_per_day": meals_per_day,
            "snacks_per_day": snacks,
            "snack_max_kcal": None,
        }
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
        except ValueError:
            _form_error(SNACKS_PER_DAY_MESSAGE, "snacks_per_day", "meal-settings")
        if snacks_per_day < SNACKS_PER_DAY_MIN or snacks_per_day > SNACKS_PER_DAY_MAX:
            _form_error(SNACKS_PER_DAY_MESSAGE, "snacks_per_day", "meal-settings")
    else:
        snacks_per_day = 1
    raw_kcal = text(form, "snack_max_kcal").replace(",", ".")
    if not raw_kcal:
        _form_error(SNACK_LIMIT_MISSING_MESSAGE, "snack_max_kcal", "meal-settings")
    snack_max_kcal = _parse_snack_kcal(raw_kcal)
    return {
        "meals_per_day": meals_per_day,
        "snacks_per_day": snacks_per_day,
        "snack_max_kcal": snack_max_kcal,
    }


def _parse_snack_kcal(raw: str) -> Decimal:
    """Лимит перекуса: конечный Decimal от 1 до 20000 или `FieldError`."""
    try:
        value = Decimal(raw)
    except (ArithmeticError, InvalidOperation):
        _form_error(SNACK_KCAL_MESSAGE, "snack_max_kcal", "meal-settings")
    if not value.is_finite() or value < SNACK_KCAL_MIN or value > SNACK_KCAL_MAX:
        _form_error(SNACK_KCAL_MESSAGE, "snack_max_kcal", "meal-settings")
    return value


def split(text_value: str) -> list[str]:
    return [part.strip() for part in text_value.split(",") if part.strip()]


def shared_fields(form: FormData, tools: list[Tool], ingredients: list[Ingredient]) -> dict[str, Any]:
    """Поля профиля из формы с ошибками, привязанными к конкретному полю (P0-04)."""
    try:
        members = validate_members(form)
    except ValidationIssue as exc:
        raise _validation_issue_error(exc) from exc
    if any(not member["id"] for member in members):
        _form_error(
            "Укажите идентификатор, имя и введённую цель каждого участника",
            "member_label",
            "members",
        )
    if len({member["id"] for member in members}) != len(members):
        _form_error("Идентификаторы участников должны различаться", "member_label", "members")
    restrictions = text(form, "restrictions_answer")
    tool_answer = text(form, "tools_answer")
    if restrictions not in {"none", "specified"}:
        _form_error("Нужны явные ответы о питании и инструментах", "restrictions_answer", "restrictions")
    if tool_answer not in {"none", "specified"}:
        _form_error("Нужны явные ответы о питании и инструментах", "tools_answer", "kitchen-tools")
    available = [str(value) for value in form.getlist("available_tool_ids")]
    if not set(available).issubset({tool.id for tool in tools}):
        _form_error(
            "Неизвестный инструмент: сначала добавьте его в справочник",
            "available_tool_ids",
            "kitchen-tools",
        )
    if tool_answer == "none":
        # Без JS снятие radio не сбрасывает чекбоксы — игнорируем их.
        available = []
    elif not available:
        _form_error(
            "Выберите инструменты или явно ответьте «ни одного»",
            "available_tool_ids",
            "kitchen-tools",
        )
    excluded = _known_ingredient_ids(form, "excluded_ingredient_ids", ingredients, "restrictions")
    dislikes = _known_ingredient_ids(form, "dislikes", ingredients, "restrictions")
    allergen_raw = text(form, "allergen_exclusions")
    allergen_length_error = validate_allergens_len(allergen_raw)
    if allergen_length_error is not None:
        _form_error(allergen_length_error, "allergen_exclusions", "restrictions")
    allergens = split(allergen_raw)
    diet_raw = text(form, "diet")
    diet_length_error = validate_diet_len(diet_raw)
    if diet_length_error is not None:
        _form_error(diet_length_error, "diet", "restrictions")
    diet = diet_raw or None
    if restrictions == "none":
        # Без JS переключение radio не сбрасывает чекбоксы и текстовые поля:
        # валидные остатки игнорируем, сохраняя профиль без ограничений.
        excluded, dislikes, allergens, diet = [], [], [], None
    address, latitude, longitude = (text(form, key) for key in ("address", "latitude", "longitude"))
    raw_location = validate_location(latitude, longitude)
    for field, message in raw_location.items():
        _form_error(message, field, "location")
    no_repeat, no_repeat_error = validate_no_repeat(text(form, "no_repeat_days"))
    if no_repeat_error is not None or no_repeat is None:
        _form_error(NO_REPEAT_MESSAGE, "no_repeat_days", "repeat-preferences")
    location: dict[str, Any] | None = None
    if address or latitude or longitude:
        location = {"address": address or None, "coordinates": None}
        if latitude or longitude:
            try:
                coordinates = Coordinates.model_validate({"latitude": latitude, "longitude": longitude})
                location["coordinates"] = coordinates.model_dump(mode="json")
            except ValidationError as exc:
                raise _location_field_error(latitude, longitude) from exc
    return {
        "members": [
            {"id": member["id"], "label": member["label"], "kcal_target": member["kcal"]}
            for member in members
        ],
        "allergen_exclusions": allergens,
        "excluded_ingredient_ids": excluded,
        "dislikes": dislikes,
        "diet": diet,
        "restrictions_answered": True,
        "available_tool_ids": available,
        "tools_answered": True,
        "no_repeat_days": no_repeat,
        "location_query": location,
    }


def _location_field_error(latitude: str, longitude: str) -> FieldError:
    """Ошибка Pydantic по координатам → `FieldError` с конкретным полем."""
    errors = validate_location(latitude, longitude)
    if "latitude" in errors:
        return FieldError(LATITUDE_MESSAGE, field="latitude", anchor="location")
    if "longitude" in errors:
        return FieldError(LONGITUDE_MESSAGE, field="longitude", anchor="location")
    return FieldError(
        "Координаты должны быть числами в допустимых пределах", field="latitude", anchor="location",
    )


def _known_ingredient_ids(
    form: FormData, name: str, ingredients: list[Ingredient], anchor: str,
) -> list[int]:
    """Список id ингредиентов из формы; неизвестный/нечисловой id — ошибка поля."""
    known = {ingredient.id for ingredient in ingredients}
    result: list[int] = []
    for value in form.getlist(name):
        try:
            ingredient_id = int(str(value))
        except (TypeError, ValueError):
            _form_error("Неизвестный ингредиент", name, anchor)
        if ingredient_id not in known:
            _form_error("Неизвестный ингредиент", name, anchor)
        result.append(ingredient_id)
    return result


def profile_from_form(form: FormData, current: FamilyProfile, catalog: CatalogService) -> FamilyProfile:
    payload = current.model_dump()
    tools = catalog.list_tools()
    try:
        payload.update(shared_fields(form, tools, catalog.list_ingredients()))
    except FieldError as exc:
        raise FieldError(
            exc.user_message, field=exc.field, anchor=exc.anchor,
            field_errors=exc.field_errors, values=_profile_form_values(form),
        ) from exc
    try:
        profile = FamilyProfile.model_validate(payload)
    except ValidationError as exc:
        raise _profile_validation_error(exc) from exc
    try:
        _ensure_tools_cover_meals(profile, catalog.list_recipes(status="approved"), tools)
    except FieldError as exc:
        raise FieldError(
            exc.user_message, field=exc.field, anchor=exc.anchor,
            values=_profile_form_values(form),
        ) from exc
    return profile


def _profile_form_values(form: FormData) -> dict[str, object]:
    """Сырые значения `/setup` для сохранения ввода при ошибке `FieldError`."""
    ids = [str(value).strip() for value in form.getlist("member_id")]
    labels = [str(value).strip() for value in form.getlist("member_label")]
    kcals = [str(value).strip() for value in form.getlist("member_kcal")]
    members = [
        {
            "id": ids[index] if index < len(ids) else "",
            "label": labels[index] if index < len(labels) else "",
            "kcal": kcals[index] if index < len(kcals) else "",
        }
        for index in range(max(len(ids), len(labels), len(kcals)))
    ] or [{"id": "", "label": "", "kcal": ""}]
    return {
        "members": members,
        "restrictions_answer": text(form, "restrictions_answer"),
        "tools_answer": text(form, "tools_answer"),
        "available_tool_ids": [str(v) for v in form.getlist("available_tool_ids")],
        "excluded_ingredient_ids": _int_list(form, "excluded_ingredient_ids"),
        "dislikes": _int_list(form, "dislikes"),
        "allergen_exclusions": text(form, "allergen_exclusions"),
        "diet": text(form, "diet"),
        "no_repeat_days": text(form, "no_repeat_days"),
        "address": text(form, "address"),
        "latitude": text(form, "latitude"),
        "longitude": text(form, "longitude"),
    }


def _int_list(form: FormData, name: str) -> list[int]:
    result: list[int] = []
    for value in form.getlist(name):
        try:
            result.append(int(str(value)))
        except (TypeError, ValueError):
            continue
    return result


def _profile_validation_error(exc: ValidationError) -> FieldError:
    """Pydantic `ValidationError` профиля → `FieldError` с понятным полем."""
    field, message = _first_validation_error(exc)
    return FieldError(message, field=field, anchor=_anchor_for(field))


def _first_validation_error(exc: ValidationError) -> tuple[str, str]:
    """Первое значимое поле и русское сообщение из ошибок Pydantic."""
    errors = exc.errors()
    if not errors:
        return "members", MEMBERS_MESSAGE
    error = errors[0]
    loc = [str(part) for part in error.get("loc", ())]
    field = _field_from_loc(loc)
    message = _message_for(error, field)
    return field, message


def _field_from_loc(loc: list[str]) -> str:
    if not loc:
        return "members"
    head = loc[0]
    if head == "members":
        if len(loc) > 2 and loc[2] == "kcal_target":
            return "member_kcal"
        if len(loc) > 2 and loc[2] == "label":
            return "member_label"
        return "member_label"
    if head == "location_query":
        if any(part == "latitude" for part in loc):
            return "latitude"
        if any(part == "longitude" for part in loc):
            return "longitude"
        if any(part == "address" for part in loc):
            return "address"
        return "latitude"
    if head in _PROFILE_FIELDS:
        return head
    return "member_label"


def _anchor_for(field: str) -> str:
    if field.startswith("member"):
        return "members"
    if field in {"latitude", "longitude", "address"}:
        return "location"
    if field in {"no_repeat_days"}:
        return "repeat-preferences"
    if field in {"available_tool_ids", "tools_answer", "tools"}:
        return "kitchen-tools"
    if field in {
        "restrictions_answer", "excluded_ingredient_ids", "dislikes", "allergen_exclusions", "diet",
    }:
        return "restrictions"
    return "members"


def _message_for(error: Any, field: str) -> str:
    """Человекочитаемое сообщение без технических деталей Pydantic."""
    kind = str(error.get("type", ""))
    if field == "member_kcal":
        return KCAL_MESSAGE
    if field == "member_label":
        if kind == "string_too_long":
            return LABEL_MESSAGE
        return MEMBERS_MESSAGE
    if field == "latitude":
        return LATITUDE_MESSAGE
    if field == "longitude":
        return LONGITUDE_MESSAGE
    if field == "no_repeat_days":
        return NO_REPEAT_MESSAGE
    if field == "allergen_exclusions":
        return f"Список аллергенов должен быть не длиннее {ALLERGENS_MAX_LEN} символов"
    if field == "diet":
        return f"Название диеты должно быть не длиннее {DIET_MAX_LEN} символов"
    ctx_message = error.get("msg")
    if isinstance(ctx_message, str) and ctx_message and not ctx_message.startswith("Value error"):
        return ctx_message
    if field.startswith("member"):
        return MEMBERS_MESSAGE
    return "Проверьте введённые данные"


def _meals_list_genitive(meals: list[str]) -> str:
    """Перечислить приёмы в родительном падеже: «завтрака, обеда и ужина»."""
    names = [_MEAL_LABELS_GENITIVE.get(meal, meal) for meal in meals]
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} и {names[-1]}"


def _ensure_tools_cover_meals(
    profile: FamilyProfile, approved: list[Recipe], tools: list[Tool],
) -> None:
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
    tool_names = {tool.id: (tool.name or "").strip() or tool.id for tool in tools}
    suggestions = ", ".join(
        tool_names.get(tool_id, tool_id)
        for tool_id, _ in sorted(unavailable.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    )
    meals = _meals_list_genitive(empty)
    hint = f". Добавьте в набор: {suggestions}" if suggestions else ""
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
