"""Финальные проверки меню (07 §4): чистая функция validate_menu."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
from itertools import pairwise

from app.log import get_logger
from app.services.contracts import (
    Ingredient,
    Meal,
    MenuDraft,
    MenuEntry,
    MenuPlan,
    MenuRequest,
    ValidationIssue,
    ValidationResult,
    WishExclude,
    WishIngredientMin,
    WishMustServe,
)
from app.services.diets import diet_matches
from app.services.planner.portions import build_entry, scale_allowed
from app.services.planner.repeat_checks import (
    entries_with_repeats,
    portion_days,
    repeat_mismatch_reasons,
    repeat_source_day,
    repeated_day_slots,
)
from app.services.recipes.tool_kinds import INVENTORY_TOOL_IDS
from app.services.shopping.requirements import menu_unresolved_reasons, shopping_list_for

log = get_logger(__name__)

_ZERO = Decimal(0)
_ONE = Decimal(1)


def _scaled_entry(entry: MenuEntry, days: Decimal) -> MenuEntry:
    """Запись-источник «готовить на два дня»: порции/масштаб/ингредиенты × days.

    Каноническая запись построена по порции одного дня; суммарная запись
    источника несёт `days` порций участников и `days` ингредиентов (КБЖУ
    порций умножаются на `days`). Так `build_entry`-канон остаётся санитаром
    правил порций, а суммарные порции проверяются сравнением с ним.
    """
    updates = {name: getattr(entry, name) for name in MenuEntry.model_fields}
    for field in ("recipe_scale", "cooked_servings", "unused_servings"):
        value = getattr(entry, field)
        updates[field] = value * days if value is not None else None
    updates["portions"] = [
        portion.model_copy(update={
            "servings": portion.servings * days,
            "weight_g": portion.weight_g * days if portion.weight_g is not None else None,
            "nutrients": portion.nutrients.scaled(days),
        })
        for portion in entry.portions or []
    ]
    updates["ingredients"] = [
        item.model_copy(update={"quantity": item.quantity * days})
        for item in entry.ingredients
    ]
    return entry.model_copy(update=updates)


def unresolved_message(ingredients: dict[int, Ingredient], unresolved: list[int]) -> str:
    """Названия и требуемые единицы вместо сырых id; речь о коэффициентах пересчёта."""
    known = [
        (ingredients[item].name, ingredients[item].unit)
        for item in unresolved if item in ingredients
    ]
    if not known:
        return (
            "у нескольких продуктов не хватает коэффициентов пересчёта единиц — "
            "проверьте плотность и граммы на штуку в справочнике ингредиентов"
        )
    shown = known[:3]
    suffix = f" и ещё {len(known) - len(shown)}" if len(known) > len(shown) else ""
    products = ", ".join(f"{name} ({unit})" for name, unit in shown)
    return (
        f"не хватает коэффициентов пересчёта единиц для продуктов: {products}{suffix} — "
        "проверьте плотность и граммы на штуку в справочнике ингредиентов"
    )


def _unresolved_message(menu: MenuDraft | MenuPlan, unresolved: list[int]) -> str:
    """Названия, единицы и причина вместо сырых id (E2E-25, 08 §2)."""
    ingredients = {
        ingredient_id: ingredient
        for snapshot in menu.recipe_snapshots
        for ingredient_id, ingredient in snapshot.ingredients.items()
    }
    base = unresolved_message(ingredients, unresolved)
    reasons = menu_unresolved_reasons(menu)
    details: list[str] = []
    for item in unresolved:
        name = ingredients[item].name if item in ingredients else None
        reason = reasons.get(item)
        if not name or not reason:
            continue
        # Общий fallback без конкретных единиц дублирует base и содержит слово
        # «количество»; показываем только предметные причины (единицы/плотность).
        if reason.startswith("не удалось перевести количество в единицы продукта"):
            continue
        details.append(f"{name} — {reason}")
    if not details:
        return base
    return base + " Подробности: " + "; ".join(details[:3]) + "."


def menu_entries(
    menu: MenuDraft | MenuPlan, request: MenuRequest,
) -> list[MenuEntry]:
    """Записи меню с учётом «готовить на два дня» (P2-03).

    При `cook_two_days` слоты обедов/ужинов/доп. приёмов/перекусов дня N+1
    обязаны повторять день N (`two_days.REPEATED_MEALS`). Поиск подбирает
    только дни-источники (`request.planned_days()`), поэтому для проверки
    недостающие слоты дней-повторов достраиваются копиями источника, а уже
    записанные — проверяются на совпадение с ним (`repeat_mismatch`).
    Без флага возвращаются исходные записи без изменений.
    """
    source = list(menu.entries)
    if not request.cook_two_days:
        return source
    return entries_with_repeats(source, request)


def _check_two_days(
    menu: MenuDraft | MenuPlan, request: MenuRequest, issues: list[ValidationIssue],
) -> None:
    """Слоты дней-повторов совпадают с днём-источником (P2-03).

    Обязательно: тот же рецепт, масштаб, состав порций и КБЖУ. Суммарные
    порции (ингредиенты/масштаб) могут быть «готовим на два дня» — они
    проверяются обычными правилами масштаба/порций.
    """
    if not request.cook_two_days:
        return
    by_slot = {(entry.day, entry.meal, entry.slot_index): entry for entry in menu.entries}
    for day, meal, slot_index in sorted(repeated_day_slots(request)):
        repeated = by_slot.get((day, meal, slot_index))
        source = by_slot.get((day - 1, meal, slot_index))
        if repeated is None or source is None or repeated.recipe_id is None:
            continue
        reasons = repeat_mismatch_reasons(source, repeated, request)
        if reasons:
            issues.append(ValidationIssue(
                code="repeat_mismatch",
                message=(
                    f"день {day}: {request.slot_label(meal, slot_index).lower()} "
                    f"должен повторять день {day - 1} (режим «готовить на два дня»): "
                    + "; ".join(reasons)
                ),
                day=day,
                meal=meal,
            ))


def validate_menu(
    menu: MenuDraft | MenuPlan,
    request: MenuRequest,
    history_recipe_ids: dict[int, list[str]] | None = None,
) -> ValidationResult:
    """Все проверки 07 §4. history_recipe_ids: смещение принятой даты от
    даты начала запроса; прошлые и будущие даты проверяются одинаково.

    P2-03: при `cook_two_days` слоты дней-повторов (обед/ужин/доп. приёмы/
    перекусы дня N+1) обязаны повторять день N — это намеренный повтор и
    исключается из `repeat_window`.
    """
    issues: list[ValidationIssue] = []
    history = history_recipe_ids or {}
    recipes = {snap.recipe.id: snap.recipe for snap in menu.recipe_snapshots}
    available_tools = set(request.available_tool_ids) | INVENTORY_TOOL_IDS
    allergens = set(request.allergen_exclusions)
    excluded = set(request.excluded_ingredient_ids) | set(request.menu_excluded_ingredient_ids)
    is_plan = isinstance(menu, MenuPlan)
    entries = menu_entries(menu, request)
    _check_two_days(menu, request, issues)
    repeated_slots = repeated_day_slots(request)

    if request.validate_for_generation():
        issues.append(ValidationIssue(code="invalid_request", message="анкета не готова к расчёту"))
    if set(request.meals) != {"zavtrak", "obed", "uzhin"} or len(request.meals) != 3:
        issues.append(ValidationIssue(code="empty_slot", message="нужны все три приёма"))
    if len({member.id for member in request.members}) != len(request.members):
        issues.append(ValidationIssue(code="member_mismatch", message="повторяются участники"))
    slot_keys = {(entry.day, entry.meal, entry.slot_index) for entry in entries}
    if len(slot_keys) != len(entries):
        issues.append(ValidationIssue(code="duplicate_slot", message="повторяются слоты"))
    # ---------------------------------------------------------- слоты
    by_slot: dict[tuple[int, Meal, int], MenuEntry] = {}
    for entry in entries:
        by_slot[(entry.day, entry.meal, entry.slot_index)] = entry

    if is_plan and len(entries) != request.slot_count:
        issues.append(ValidationIssue(
            code="empty_slot", message=f"в плане должно быть ровно {request.slot_count} приёмов",
        ))
    if any(entry.day >= request.duration_days for entry in entries):
        issues.append(ValidationIssue(code="invalid_day", message="номер дня вне периода меню"))

    # P2-03: «готовить на два дня» — обед/ужин/доп. приёмы/перекусы дней
    # N+1 достраиваются из дня N (`menu_entries`), поэтому обязательны
    # только слоты подбираемых дней (`planned_days`); завтрак каждого дня
    # подбирается отдельно и проверяется как обычно. Для дней-повторов,
    # обед/ужин которых не пришёл из источника (поиск не успел подобрать
    # день-источник), это честный `empty_slot`.
    required_days = set(request.planned_days()) if request.cook_two_days else set(
        range(request.duration_days)
    )
    for day in range(request.duration_days):
        for meal, slot_index in request.slot_specs:
            slot_entry = by_slot.get((day, meal, slot_index))
            if slot_entry is None or slot_entry.recipe_id is None or not slot_entry.portions:
                if request.cook_two_days and day not in required_days:
                    continue
                issues.append(
                    ValidationIssue(
                        code="empty_slot",
                        message=(
                            f"День {day + 1}, {request.slot_label(meal, slot_index)}: "
                            "блюдо не выбрано"
                        ),
                        day=day,
                        meal=meal,
                    )
                )

    # ------------------------------------------ ограничения/инструменты/повторы
    occurrences: list[tuple[int, int, Meal]] = []  # (recipe_id, day, meal)
    for entry in entries:
        if entry.recipe_id is None:
            continue
        # Дни-повторы «готовить на два дня» — намеренный повтор, не
        # участвуют в проверке окна повторов (repeat_window).
        if (entry.day, entry.meal, entry.slot_index) not in repeated_slots:
            occurrences.append((entry.recipe_id, entry.day, entry.meal))
        recipe = recipes.get(entry.recipe_id)
        if recipe is None:
            issues.append(
                ValidationIssue(
                    code="recipe_unknown",
                    message=f"нет снимка рецепта id={entry.recipe_id}",
                    day=entry.day,
                    meal=entry.meal,
                )
            )
            continue
        if recipe.is_demo:
            issues.append(ValidationIssue(
                code="demo_recipe",
                message=f"демонстрационный рецепт id={recipe.id} не участвует в расчёте меню",
                day=entry.day, meal=entry.meal,
            ))
        if (
            recipe.approval_issues()
            or recipe.status != "approved"
            or not recipe.supports_meal(entry.meal)
        ):
            issues.append(ValidationIssue(
                code="recipe_incomplete", message=f"рецепт id={recipe.id} непригоден для слота",
                day=entry.day, meal=entry.meal,
            ))
        member_ids = [portion.member_id for portion in entry.portions or []]
        if (
            set(member_ids) != {member.id for member in request.members}
            or len(member_ids) != len(set(member_ids))
        ):
            issues.append(ValidationIssue(
                code="member_mismatch", message="состав участников приёма не совпадает с анкетой",
                day=entry.day, meal=entry.meal,
            ))
        # P2-03: порции дня-источника и дня-повтора — норма одного дня
        # (`portion_days` = 1), поэтому канон строится по порциям как есть.
        days = (
            portion_days(request)
            if request.cook_two_days
            and repeat_source_day(entry.day, request) is None
            else _ONE
        )
        try:
            canonical = build_entry(
                recipe, entry.day, entry.meal,
                {
                    portion.member_id: portion.servings / days
                    for portion in entry.portions or []
                },
                slot_index=entry.slot_index,
            )
        except ValueError as exc:
            issues.append(ValidationIssue(
                code="portion_out_of_rules", message=str(exc), day=entry.day, meal=entry.meal,
            ))
        else:
            expected = canonical if days == _ONE else _scaled_entry(canonical, days)
            if any(
                getattr(expected, name) != getattr(entry, name)
                for name in MenuEntry.model_fields
                if name not in {"total_min", "active_min"}
            ):
                issues.append(ValidationIssue(
                    code="entry_inconsistent",
                    message="порции, КБЖУ или ингредиенты не совпадают с рецептом",
                    day=entry.day, meal=entry.meal,
                ))
        if entry.meal == "perekus" and request.snack_max_kcal is not None:
            for portion in entry.portions or []:
                if portion.nutrients.kcal / days > request.snack_max_kcal:
                    issues.append(ValidationIssue(
                        code="snack_kcal_exceeded",
                        message=(
                            f"порция перекуса {portion.nutrients.kcal / days:f} ккал превышает "
                            f"лимит {request.snack_max_kcal:f} ккал"
                        ),
                        day=entry.day,
                        meal=entry.meal,
                        member_id=portion.member_id,
                    ))
        snap = next(snap for snap in menu.recipe_snapshots if snap.recipe.id == recipe.id)
        if any(item.ingredient_id not in snap.ingredients for item in recipe.ingredients):
            issues.append(ValidationIssue(code="price_missing", message="неполный снимок ингредиентов"))
        if (
            (request.allergen_exclusions or request.diet is not None)
            and any(not ingredient.composition_reviewed for ingredient in snap.ingredients.values())
        ):
            # Fallback-меню с непроверенным составом допустимо (когда строгий
            # пул не покрыл слоты), но это предупреждение, а не «всё проверено»:
            # код входит в неблокирующие для поиска и сервиса, validation.ok=False.
            issues.append(ValidationIssue(
                code="ingredient_data_missing",
                message=(
                    "состав ингредиентов не проверен — проверьте аллергены "
                    "в карточке/настройках"
                ),
                day=entry.day, meal=entry.meal,
            ))
        for ingredient in snap.ingredients.values():
            if allergens.intersection(ingredient.allergens):
                issues.append(ValidationIssue(
                    code="allergen", message=f"аллерген в ингредиенте id={ingredient.id}",
                    day=entry.day, meal=entry.meal,
                ))
        for tool_id in recipe.tool_ids or []:
            if tool_id not in available_tools:
                issues.append(
                    ValidationIssue(
                        code="tool_missing",
                        message=f"инструмент {tool_id!r} недоступен",
                        day=entry.day,
                        meal=entry.meal,
                    )
                )
        for allergen in recipe.metadata.allergens:
            if allergen in allergens:
                issues.append(
                    ValidationIssue(
                        code="allergen",
                        message=f"аллерген {allergen!r}",
                        day=entry.day,
                        meal=entry.meal,
                    )
                )
        for ri in recipe.ingredients:
            if ri.ingredient_id in excluded:
                issues.append(
                    ValidationIssue(
                        code="excluded_ingredient",
                        message=f"исключённый ингредиент id={ri.ingredient_id}",
                        day=entry.day,
                        meal=entry.meal,
                    )
                )
        # P1-05: русская строка диеты («вегетарианская») нормализуется к тегу
        # (`vegetarian`) через `diets.diet_matches`, иначе ручной поток получал
        # ложный `diet_violation`.
        if request.diet is not None and not diet_matches(recipe.metadata.diet_tags, request.diet):
            issues.append(
                ValidationIssue(
                    code="diet_violation",
                    message=f"рецепт не соответствует диете {request.diet!r}",
                    day=entry.day,
                    meal=entry.meal,
                )
            )

    # ------------------------------------------------------- окно повторов
    window = request.no_repeat_days
    seen_by_recipe: dict[int, list[int]] = {}
    for recipe_id, day, meal in occurrences:
        seen_by_recipe.setdefault(recipe_id, []).append(day)
        for offset, ids in history.items():
            if str(recipe_id) in ids and abs(day - offset) < window:
                issues.append(
                    ValidationIssue(
                        code="repeat_window",
                        message=f"рецепт id={recipe_id} повторяется раньше {window} дней",
                        day=day,
                        meal=meal,
                    )
                )
    for recipe_id, used_days in seen_by_recipe.items():
        used_days.sort()
        for prev, cur in pairwise(used_days):
            if cur - prev < window:
                issues.append(
                    ValidationIssue(
                        code="repeat_window",
                        message=f"рецепт id={recipe_id} повторяется раньше {window} дней",
                        day=cur,
                    )
                )

    # ------------------------------------------------------------- калории
    kcal_by_day_member: dict[tuple[int, str], Decimal] = {}
    for entry in entries:
        for portion in entry.portions or []:
            key = (entry.day, portion.member_id)
            kcal_by_day_member[key] = kcal_by_day_member.get(key, _ZERO) + portion.nutrients.kcal

    for day in range(request.duration_days):
        for member in request.members:
            kcal = kcal_by_day_member.get((day, member.id))
            if kcal is None:
                if is_plan:
                    issues.append(
                        ValidationIssue(
                            code="empty_slot",
                            message=f"нет порций участника {member.id}",
                            day=day,
                            member_id=member.id,
                        )
                    )
                continue
            tolerance = member.kcal_target * request.kcal_tolerance_pct / 100
            if abs(kcal - member.kcal_target) > tolerance:
                issues.append(
                    ValidationIssue(
                        code="kcal_out_of_range",
                        message=(
                            f"день {day}: {kcal} ккал при цели {member.kcal_target} "
                            f"(±{request.kcal_tolerance_pct}%)"
                        ),
                        day=day,
                        member_id=member.id,
                    )
                )

    # -------------------------------------------- порции/масштаб/остаток
    for entry in entries:
        if entry.recipe_id is None:
            continue
        recipe = recipes.get(entry.recipe_id)
        if recipe is None:
            continue
        # Согласие порций с `cooked_servings` и допустимость масштаба
        # (`scale_allowed`) — в том числе для дней-повторов «готовить на два дня».
        if entry.portions:
            s_total = sum((p.servings for p in entry.portions), _ZERO)
            if entry.cooked_servings is not None and s_total > entry.cooked_servings:
                issues.append(
                    ValidationIssue(
                        code="portion_out_of_rules",
                        message="съедено больше приготовленного",
                        day=entry.day,
                        meal=entry.meal,
                    )
                )
        if entry.recipe_scale is not None and not scale_allowed(recipe, entry.recipe_scale):
            scale_days = (
                portion_days(request)
                if request.cook_two_days
                and repeat_source_day(entry.day, request) is None
                else _ONE
            )
            if not (scale_days > _ONE and scale_allowed(recipe, entry.recipe_scale / scale_days)):
                issues.append(
                    ValidationIssue(
                        code="scale_out_of_rules",
                        message=f"масштаб {entry.recipe_scale} недопустим",
                        day=entry.day,
                        meal=entry.meal,
                    )
                )

    # ------------------------------------------------------------- пожелания
    for wish in request.wishes:
        if isinstance(wish, WishMustServe):
            if not any(
                rid == wish.recipe_id and d == wish.day and m == wish.meal for rid, d, m in occurrences
            ):
                issues.append(
                    ValidationIssue(
                        code="wish_not_served",
                        message=f"обязательный рецепт id={wish.recipe_id} не подан",
                        day=wish.day,
                        meal=wish.meal,
                    )
                )
        elif isinstance(wish, WishExclude):
            for rid, day, meal in occurrences:
                recipe = recipes.get(rid)
                if recipe and any(ri.ingredient_id == wish.ingredient_id for ri in recipe.ingredients):
                    issues.append(
                        ValidationIssue(
                            code="wish_exclude",
                            message=f"исключённый пожеланием ингредиент id={wish.ingredient_id}",
                            day=day,
                            meal=meal,
                        )
                    )
    for wish in request.wishes:
        if isinstance(wish, WishIngredientMin):
            count = 0
            for rid, _day, meal in occurrences:
                if meal != wish.meal:
                    continue
                wish_snapshot = next((s for s in menu.recipe_snapshots if s.recipe.id == rid), None)
                if wish_snapshot is None:
                    continue
                for ri in wish_snapshot.recipe.ingredients:
                    ing = wish_snapshot.ingredients.get(ri.ingredient_id)
                    if ing is not None and (
                        wish.ingredient_group == ing.department
                        or wish.ingredient_group == ing.name
                        or wish.ingredient_group in ing.aliases
                    ):
                        count += 1
                        break
            if count < wish.times:
                issues.append(
                    ValidationIssue(
                        code="wish_not_met",
                        message=(
                            f"группа {wish.ingredient_group!r} в {wish.meal}: "
                            f"{count} < {wish.times}"
                        ),
                        meal=wish.meal,
                    )
                )

    # ------------------------------------------------------------ закупка
    requirements = shopping_list_for(menu)
    if requirements.unresolved:
        issues.append(ValidationIssue(
            code="ingredient_data_missing",
            message=_unresolved_message(menu, requirements.unresolved),
        ))
    if requirements.home_confirmation_pending:
        issues.append(ValidationIssue(code="home_unconfirmed", message="домашние запасы не подтверждены"))
    if menu.price_snapshot is not None and (
        menu.price_snapshot.store_context.id != request.store_id
        or menu.price_snapshot.shopping_date != request.shopping_date
        or menu.price_snapshot.loyalty_card_enabled != request.loyalty_card_enabled
    ):
        issues.append(ValidationIssue(code="snapshot_mismatch", message="снимок цен не соответствует анкете"))
    quote = menu.quote if isinstance(menu, MenuDraft) else menu.basket_quote
    if quote is not None:
        if quote.budget_status == "over_limit":
            issues.append(
                ValidationIssue(code="budget_exceeded", message="закупка выше бюджета +резерв")
            )
        elif quote.budget_status == "unknown":
            issues.append(
                ValidationIssue(code="price_missing", message="цены покрыты не полностью")
            )
        if quote.missing:
            issues.append(
                ValidationIssue(
                    code="price_missing",
                    message=f"нет цен на ингредиенты {quote.missing}",
                )
            )
        if quote.stale:
            issues.append(
                ValidationIssue(
                    code="price_stale", message=f"устаревшие цены на {quote.stale}"
                )
            )
        if quote.home_confirmation_pending and not requirements.home_confirmation_pending:
            issues.append(
                ValidationIssue(
                    code="home_unconfirmed", message="домашние запасы не подтверждены"
                )
            )

    ok = not issues
    if not ok:
        log.info("validate_menu: %d проблем (%s)", len(issues), Counter(i.code for i in issues))
    return ValidationResult(ok=ok, issues=issues)
