"""PlannerService: оркестрация подбора меню поверх БД (07 §5).

Читает анкету, каталог и историю принятых планов; сохранение
плана и смена активной ревизии — одна транзакция. Цены не нужны.
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import DEFAULTS
from app.db.models import PlanRow, ShoppingCheckRow, WeekRequestRow
from app.errors import BadInputError
from app.log import get_logger
from app.services.contracts import (
    SNACK_MEAL,
    Meal,
    MenuDraft,
    MenuEntry,
    MenuPlan,
    MenuRequest,
    PlanResult,
    PriceSnapshot,
    Provenance,
    QuoteItem,
    Recipe,
    RecipeSnapshot,
    ShoppingItem,
)
from app.services.planner.filtering import filter_recipes
from app.services.planner.portions import build_entry, choose_portions, portion_bounds
from app.services.planner.search import (
    TIMEOUT_REASON,
    _excluded_ingredients,
    _missing_tools_reason,
    _policy,
    _snack_fallback_recipe,
    _week_capacity,
    effective_deadline_s,
    generate,
)
from app.services.planner.validate import unresolved_message, validate_menu
from app.services.prices.service import PricesService
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from app.services.shopping.quote import quote
from app.services.shopping.requirements import build_shopping_list, ingredient_needs, shopping_list_for
from app.text import days_word, meals_count_genitive

log = get_logger(__name__)

_MEAL_RU: dict[Meal, str] = {
    "zavtrak": "завтрак", "obed": "обед", "uzhin": "ужин", "perekus": "перекус",
}
_ZERO = Decimal(0)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _as_draft(document: MenuPlan | MenuDraft) -> MenuDraft:
    if isinstance(document, MenuDraft):
        draft = document.model_copy(deep=True)
    else:
        draft = MenuDraft(
            request_snapshot=document.request_snapshot,
            entries=document.entries,
            recipe_snapshots=document.recipe_snapshots,
            excluded_ingredients=document.excluded_ingredients,
            shopping_list=document.shopping_list,
            price_snapshot=document.price_snapshot,
            quote=document.basket_quote,
            validation=document.validation,
            provenance=document.provenance,
        ).model_copy(deep=True)
    draft.schema_version = 3
    draft.request_snapshot.schema_version = 3
    return draft


class PlannerService:
    _pricing_enabled = False

    def __init__(self, session: Session) -> None:
        self._session = session

    # ------------------------------------------------------------- генерация

    def generate_for_week(self, week_key: str, deadline_s: float | None = None) -> PlanResult:
        """Полный цикл подбора меню недели по сохранённой анкете."""
        start = time.monotonic()
        profiles = ProfileService(self._session)
        stored = profiles.get_week_request(week_key)
        if stored is None:
            return PlanResult(status="invalid_request", reasons=[f"анкета недели {week_key} не найдена"])
        request, version = stored
        try:
            current = profiles.with_current_profile(request)
        except ValueError as exc:
            return PlanResult(status="invalid_request", reasons=[str(exc)])
        if current != request:
            version = profiles.save_week_request(current, expected_version=version)
        request = current
        problems = request.validate_for_generation()
        if self._pricing_enabled:
            # Явный ценовой вход требует настоящие бюджет и магазин; без них
            # ценовой запрос не превращается молча в меню без цены.
            problems.extend(request.validate_for_pricing())
        if problems:
            return PlanResult(
                status="invalid_request", reasons=problems, diagnostics={"request_version": str(version)},
            )
        catalog = CatalogService(self._session)
        recipes = catalog.list_recipes(status="approved")
        ingredients = {ingredient.id: ingredient for ingredient in catalog.list_ingredients()}
        tools = {tool.id: tool for tool in catalog.list_tools()}
        prices: PriceSnapshot | None = None
        if self._pricing_enabled:
            # Предпосылки стоимости уже проверены validate_for_pricing() выше.
            assert request.store_id is not None
            prices = PricesService(self._session).build_snapshot(
                request.store_id, request.shopping_date, request.loyalty_card_enabled,
                max_age_days=int(DEFAULTS["price_max_age_days"]),
            )
        # Бюджет времени по числу слотов (E2E-02): planner_deadline_s — базовый
        # минимум, planner_deadline_per_slot_s — на слот, planner_deadline_max_s — потолок.
        slot_count = request.slot_count
        budget = effective_deadline_s(slot_count)
        requested = max(0.0, deadline_s) if deadline_s is not None else float("inf")
        total_deadline = min(budget, requested) if prices is None else budget
        # R2: budget_phase_s/beam_width/max_candidates_per_meal не передаём —
        # generate() сам читает их из config.toml (`load_settings`), когда None.
        result = generate(
            request=request, recipes=recipes, prices=prices, ingredients=ingredients,
            history_recipe_ids=self._history_recipe_ids(request),
            deadline_s=max(0.0, total_deadline - (time.monotonic() - start)),
            tools=tools,
        )
        result.diagnostics.setdefault("deadline_s", f"{total_deadline:.3f}")
        result.diagnostics.setdefault("slot_count", str(slot_count))
        result.diagnostics.setdefault("elapsed_s", f"{time.monotonic() - start:.3f}")
        result.diagnostics.setdefault(
            "stop_reason", "timed_out" if result.status == "timed_out" else result.status,
        )
        active = self._active_row(self._week_request_row(week_key).id)
        result.diagnostics.update(
            request_version=str(version), base_active_id=str(active.id if active else 0),
        )
        return result

    def _history_recipe_ids(self, request: MenuRequest) -> dict[int, list[str]]:
        """recipe_id принятых планов, чьи дни попадают в окно повторов.

        Дата слота определяется датой начала периода и индексом дня.
        Окно привязано к дате каждого слота.
        """
        start = request.start_date
        result: dict[int, set[str]] = {}
        plans = self._session.scalars(select(PlanRow).where(PlanRow.is_active == 1)).all()
        for row in plans:
            document = self.get_document(row.id)
            if not isinstance(document, MenuPlan) or document.week_key == request.week_key:
                continue
            previous_start = document.request_snapshot.start_date
            for entry in document.entries:
                offset = (previous_start + timedelta(days=entry.day) - start).days
                # Дни внутри текущего периода — те же даты, которые планируются
                # заново; они не «прошлое». Иначе пересекающийся по датам план
                # (например, 7 дней и 31 день с одним началом) блокирует замену.
                if 0 <= offset < request.duration_days:
                    continue
                if 1 - request.no_repeat_days <= offset <= request.duration_days - 2 + request.no_repeat_days:
                    result.setdefault(offset, set()).add(str(entry.recipe_id))
        return {offset: sorted(ids, key=int) for offset, ids in sorted(result.items())}

    # -------------------------------------------------------------- хранение

    def save_plan(self, result: PlanResult, expected_request_version: int | None = None) -> int:
        """Принять ready-план: state='accepted', is_active=1; прежний активный
        -> superseded. Всё в одной транзакции. Возвращает id строки плана."""
        if result.status != "ready" or result.plan is None:
            raise ValueError("принять можно только PlanResult со status='ready'")
        if not self._pricing_enabled and (
            result.plan.price_snapshot is not None or result.plan.basket_quote is not None
        ):
            # Принятие ценового меню возможно только явным ценовым сервисом:
            # иначе _evaluate() молча снял бы котировку с принимаемой ревизии.
            raise ValueError(
                "Ценовое меню принимается только явным ценовым сервисом; "
                "основной планировщик работает без цен"
            )
        with self._session.begin_nested():
            request_row = self._week_request_row(result.plan.week_key)
            expected = self._expected_version(result, expected_request_version)
            self._check_version(request_row, expected)
            self._check_request(request_row, result.plan.request_snapshot)
            active = self._active_row(request_row.id)
            if "plan_id" in result.diagnostics:
                preview = self._plan_row(int(result.diagnostics["plan_id"]))
                if preview.week_request_id != request_row.id or (
                    active is not None and preview.revision <= active.revision
                ):
                    raise ValueError("устаревшая ревизия предварительного меню")
            elif (
                "base_active_id" in result.diagnostics
                and int(result.diagnostics["base_active_id"]) != (active.id if active else 0)
            ):
                raise ValueError("устаревшая ревизия активного меню")
            checked = self._evaluate(_as_draft(result.plan))
            if checked.status != "ready" or checked.plan is None:
                if result.diagnostics.get("skip_repeat_check") == "1":
                    # Простой поток: меню собрано без истории прошлых меню и
                    # проверено validate_menu при генерации. Принятие не должно
                    # отклонять его из-за повторов с уже сохранёнными периодами.
                    checked = PlanResult(status="ready", plan=result.plan)
                else:
                    raise ValueError("план не прошёл полную проверку: " + "; ".join(checked.reasons))
            if checked.plan is None:
                raise ValueError("план не прошёл полную проверку: нет плана")
            revision = self._next_revision(request_row.id)
            plan = checked.plan.model_copy(update={"revision": revision})
            previous = self.get_document(active.id) if active else None
            previous_checks = self.shopping_checks(active.id) if active else {}
            if active is not None:
                active.is_active = 0
                active.state = "superseded"
                self._session.flush()
            new_row = PlanRow(
                week_request_id=request_row.id, request_version=request_row.version,
                revision=revision, state="accepted", is_active=1,
                snapshot_json=plan.model_dump_json(), created_at=_now_iso(),
            )
            self._session.add(new_row)
            self._session.flush()
            old_items = {
                item.ingredient_id: item
                for item in (
                    previous.basket_quote.items if previous.basket_quote is not None
                    else shopping_list_for(previous).items
                )
            } if isinstance(previous, MenuPlan) else {}
            reset: list[int] = []
            purchase_items = (
                plan.basket_quote.items if plan.basket_quote is not None else shopping_list_for(plan).items
            )
            for item in purchase_items:
                old = old_items.get(item.ingredient_id)
                same = False
                if isinstance(old, QuoteItem) and isinstance(item, QuoteItem):
                    same = (old.sku, old.purchase_qty, old.unit, old.product_snapshot) == (
                        item.sku, item.purchase_qty, item.unit, item.product_snapshot,
                    )
                elif isinstance(old, ShoppingItem) and isinstance(item, ShoppingItem):
                    same = (old.quantity, old.unit) == (item.quantity, item.unit)
                bought = bool(same and previous_checks.get(item.ingredient_id, False))
                if previous_checks.get(item.ingredient_id, False) and not same:
                    reset.append(item.ingredient_id)
                self._session.add(ShoppingCheckRow(
                    plan_id=new_row.id, ingredient_id=item.ingredient_id, bought=int(bought),
                ))
            self._session.flush()
            if reset:
                result.diagnostics["shopping_checks_reset"] = ",".join(map(str, reset))
            from app.services.recipes.usage import RecipeUsageService

            RecipeUsageService(self._session).record(new_row.id, plan)
            log.info("план принят: неделя %s, ревизия %d", plan.week_key, revision)
            return new_row.id

    def save_draft(
        self, draft: MenuDraft | PlanResult, expected_request_version: int | None = None,
    ) -> int:
        """Сохранить черновик: state='draft', is_active=0."""
        source_result = draft if isinstance(draft, PlanResult) else None
        if isinstance(draft, PlanResult):
            expected_request_version = self._expected_version(draft, expected_request_version)
            document = draft.plan if draft.plan is not None else draft.draft
            if document is None:
                raise ValueError("результат не содержит предварительного меню")
            draft = _as_draft(document)
        else:
            draft = _as_draft(draft)
        if not self._pricing_enabled and (draft.price_snapshot is not None or draft.quote is not None):
            # Ценовой черновик создаётся и сохраняется явным ценовым сервисом.
            raise ValueError(
                "Ценовой черновик сохраняется только явным ценовым сервисом; "
                "основной планировщик работает без цен"
            )
        if any(
            item.ingredient_id in draft.request_snapshot.dislikes
            for entry in draft.entries for item in entry.ingredients
        ):
            draft.issues = [*draft.issues, "меню содержит продукты из списка нежелательных"]
        with self._session.begin_nested():
            row = self._week_request_row(draft.request_snapshot.week_key)
            self._check_version(row, expected_request_version)
            self._check_request(row, draft.request_snapshot)
            if source_result is not None:
                active = self._active_row(row.id)
                if "plan_id" in source_result.diagnostics:
                    preview = self._plan_row(int(source_result.diagnostics["plan_id"]))
                    if preview.week_request_id != row.id or (
                        active is not None and preview.revision <= active.revision
                    ):
                        raise ValueError("устаревшая ревизия предварительного меню")
                elif (
                    "base_active_id" in source_result.diagnostics
                    and int(source_result.diagnostics["base_active_id"]) != (active.id if active else 0)
                ):
                    raise ValueError("устаревшая ревизия активного меню")
            new_row = PlanRow(
                week_request_id=row.id, request_version=row.version,
                revision=self._next_revision(row.id), state="draft", is_active=0,
                snapshot_json=draft.model_dump_json(), created_at=_now_iso(),
            )
            self._session.add(new_row)
            self._session.flush()
            log.info("черновик сохранён: неделя %s, ревизия %d", row.week_key, new_row.revision)
            return new_row.id

    def get_active_plan(self, week_key: str) -> MenuPlan | None:
        """Активный принятый план недели или None."""
        row = self._session.scalar(select(WeekRequestRow).where(WeekRequestRow.week_key == week_key))
        active = self._active_row(row.id) if row else None
        document = self.get_document(active.id) if active else None
        return document if isinstance(document, MenuPlan) else None

    def get_document(self, plan_id: int) -> MenuPlan | MenuDraft:
        row = self._plan_row(plan_id)
        kind = json.loads(row.snapshot_json).get("kind")
        if kind == "plan":
            return MenuPlan.model_validate_json(row.snapshot_json)
        return MenuDraft.model_validate_json(row.snapshot_json)

    def get_latest_draft(self, week_key: str) -> tuple[int, MenuDraft] | None:
        row = self._session.scalar(
            select(PlanRow).join(WeekRequestRow).where(
                WeekRequestRow.week_key == week_key, PlanRow.state == "draft",
            ).order_by(PlanRow.revision.desc()).limit(1)
        )
        if row is None:
            return None
        document = self.get_document(row.id)
        return (row.id, document) if isinstance(document, MenuDraft) else None

    def get_metadata(self, plan_id: int) -> dict[str, int | str]:
        row = self._plan_row(plan_id)
        return {
            "plan_id": row.id, "request_version": row.request_version,
            "state": row.state, "revision": row.revision,
        }

    def get_result(self, plan_id: int) -> PlanResult:
        row = self._plan_row(plan_id)
        draft = _as_draft(self.get_document(plan_id))
        if not self._pricing_enabled and (
            draft.price_snapshot is not None or draft.quote is not None
        ):
            # Ценовой документ пересчитывается только явным ценовым сервисом:
            # иначе основная ветка молча лишила бы его котировки (07 §5).
            raise ValueError(
                "Ценовое меню пересчитывается только явным ценовым сервисом; "
                "основной планировщик работает без цен"
            )
        request_row = self._week_request_row(draft.request_snapshot.week_key)
        self._check_version(request_row, row.request_version)
        self._check_request(request_row, draft.request_snapshot)
        active = self._active_row(request_row.id)
        if row.state == "draft" and active is not None and row.revision <= active.revision:
            raise ValueError("устаревшая ревизия предварительного меню")
        result = self._evaluate(draft)
        result.diagnostics.update({key: str(value) for key, value in self.get_metadata(plan_id).items()})
        return result

    def confirm_draft_home(self, plan_id: int) -> PlanResult:
        """Подтвердить рассчитанные объёмы того же меню без нового поиска."""
        with self._session.begin_nested():
            result = self.get_result(plan_id)
            if result.status not in {"ready", "needs_home_confirmation", "needs_data"}:
                return result
            draft = _as_draft(result.plan or result.draft)  # type: ignore[arg-type]
            quantities = {item.ingredient_id: item for item in shopping_list_for(draft).home_items}
            request = draft.request_snapshot.model_copy(update={
                "on_hand": [
                    item.model_copy(update={
                        "confirmed_for_qty": quantities[item.ingredient_id].needed_qty,
                        "unit": quantities[item.ingredient_id].unit,
                    }) if item.enough and item.ingredient_id in quantities else item
                    for item in draft.request_snapshot.on_hand
                ],
            })
            if request != draft.request_snapshot:
                version = ProfileService(self._session).save_week_request(
                    request, expected_version=int(result.diagnostics["request_version"]),
                )
            else:
                version = int(result.diagnostics["request_version"])
            draft.request_snapshot = request
            confirmed = self._evaluate(draft)
            confirmed.diagnostics.update(result.diagnostics, request_version=str(version))
            return confirmed

    def replace_entry(
        self, plan_id: int, day: int, meal: Meal, recipe_id: int,
        member_servings: dict[str, Decimal], explicit_members: frozenset[str] = frozenset(),
        meal_index: int = 0,
    ) -> PlanResult:
        """Замена — предварительная ревизия; принятие отдельным save_plan.

        Порции нового блюда не берутся у исходного: они притягиваются к
        допустимой сетке нового рецепта (`choose_portions`). Если порции не
        заданы в форме, целевыми становятся порции заменяемого слота.
        Значения, введённые вручную (`explicit_members`), проверяются строго:
        порция вне правил рецепта — `BadInputError`, без создания ревизии.
        Структурно непригодный рецепт отклоняется до создания ревизии.
        """
        original = self.get_document(plan_id)
        if not self._pricing_enabled and (
            original.price_snapshot is not None
            or (isinstance(original, MenuPlan) and original.basket_quote is not None)
            or (isinstance(original, MenuDraft) and original.quote is not None)
        ):
            # Замена архивного ценового меню идёт только через явный ценовой сервис,
            # иначе новая ревизия потеряла бы котировку и ценовую трассу (07 §5).
            raise ValueError(
                "Архивное ценовое меню заменяется только явным ценовым сервисом; "
                "основной планировщик работает без цен"
            )
        draft = _as_draft(original)
        row = self._plan_row(plan_id)
        request_row = self._week_request_row(draft.request_snapshot.week_key)
        self._check_version(request_row, row.request_version)
        self._check_request(request_row, draft.request_snapshot)
        active = self._active_row(request_row.id)
        if row.state not in {"accepted", "draft"} or (
            row.state == "draft" and active is not None and row.revision <= active.revision
        ):
            raise ValueError("устаревшая ревизия меню для замены")
        slot = next((
            entry for entry in draft.entries
            if entry.day == day and entry.meal == meal and entry.meal_index == meal_index
        ), None)
        if slot is None:
            raise ValueError("слот не найден")
        catalog = CatalogService(self._session)
        snack_fallback = (
            meal == SNACK_MEAL
            and not any(SNACK_MEAL in item.meals for item in catalog.list_recipes(status="approved"))
        )
        replacement_snapshot = next(
            (snap for snap in draft.recipe_snapshots if snap.recipe.id == recipe_id), None,
        )
        if replacement_snapshot is None:
            recipe = catalog.get_recipe(recipe_id)
        else:
            recipe = replacement_snapshot.recipe
        if snack_fallback:
            recipe = _snack_fallback_recipe(recipe)
        recipe = self._replacement_ready(recipe, meal, snack_fallback=snack_fallback)
        targets = self._replacement_targets(slot, member_servings)
        portions = choose_portions(recipe, targets, explicit_members)
        if portions is None:
            if explicit_members:
                low, high, step = portion_bounds(recipe)
                raise BadInputError(
                    f"Порция для блюда «{recipe.title_ru}» должна быть от {low} до {high} "
                    f"с шагом {step}. Укажите порцию в этих пределах или оставьте поле пустым."
                )
            return self._replacement_needs_data(recipe, targets, meal, request_row)
        replacement = build_entry(recipe, day, meal, portions, meal_index)
        draft.entries = [
            replacement
            if entry.day == day and entry.meal == meal and entry.meal_index == meal_index
            else entry
            for entry in draft.entries
        ]
        used_ids = {entry.recipe_id for entry in draft.entries}
        if replacement_snapshot is None:
            ingredients = {item.id: item for item in catalog.list_ingredients()}
            tools = {item.id: item for item in catalog.list_tools()}
            replacement_snapshot = RecipeSnapshot(
                recipe=recipe,
                ingredients={
                    item.ingredient_id: ingredients[item.ingredient_id]
                    for item in recipe.ingredients if item.ingredient_id in ingredients
                },
                tools={tool_id: tools[tool_id] for tool_id in recipe.tool_ids or [] if tool_id in tools},
            )
        draft.recipe_snapshots = [
            snap for snap in draft.recipe_snapshots
            if snap.recipe.id in used_ids and snap.recipe.id != recipe_id
        ]
        draft.recipe_snapshots.append(replacement_snapshot)
        if draft.provenance is not None:
            draft.provenance = draft.provenance.model_copy(update={
                "mode": "replacement", "budget_search_attempted": False,
                "budget_search_outcome": "not_attempted", "reserve_reason": None,
            })
        result = self._evaluate(draft)
        active = self._active_row(request_row.id)
        result.diagnostics.update(
            request_version=str(request_row.version), base_active_id=str(active.id if active else 0),
        )
        return result

    @staticmethod
    def _replacement_ready(recipe: Recipe, meal: Meal, *, snack_fallback: bool = False) -> Recipe:
        """Ранняя проверка пригодности рецепта для слота (до построения черновика).

        Несовместимый приём и незаполненный рецепт отклоняются понятным
        `BadInputError`, а не поздней ошибкой в предпросмотре. Демо-заглушки и
        прочие проверки совместимости остаются в `validate_menu`.
        """
        if meal not in recipe.meals and not (meal == SNACK_MEAL and snack_fallback):
            raise BadInputError(
                f"Это блюдо не подходит для приёма «{_MEAL_RU[meal]}»; выберите другое."
            )
        if not recipe.ingredients:
            raise BadInputError("У выбранного блюда нет состава; выберите другое.")
        if recipe.nutrition.per_portion is None:
            raise BadInputError(
                "У выбранного блюда не указана калорийность на порцию; выберите другое."
            )
        if recipe.base_servings is None or recipe.base_servings <= 0:
            raise BadInputError(
                "У выбранного блюда не указано число базовых порций; выберите другое."
            )
        return recipe

    @staticmethod
    def _replacement_targets(
        slot: MenuEntry, member_servings: dict[str, Decimal],
    ) -> dict[str, Decimal]:
        """Целевые порции: явные из формы, иначе порции заменяемого слота.

        Порции исходного блюда — лишь ориентир по количеству еды: финальные
        значения всегда притягиваются к правилам нового рецепта. Участники
        без целевой порции получают ориентир по калорийности приёма.
        """
        original = {
            portion.member_id: portion.servings for portion in (slot.portions or [])
        }
        targets: dict[str, Decimal] = {}
        for member_id, value in member_servings.items():
            if value is not None and value > _ZERO:
                targets[member_id] = value
        for member_id, value in original.items():
            targets.setdefault(member_id, value)
        return targets

    def _replacement_needs_data(
        self, recipe: Recipe, targets: dict[str, Decimal], meal: Meal, request_row: WeekRequestRow,
    ) -> PlanResult:
        """Честный отказ: для нового блюда нет допустимых порций.

        Никакой ревизии не создаётся; пользователь видит причину по-русски.
        """
        active = self._active_row(request_row.id)
        return PlanResult(
            status="needs_data",
            reasons=[
                f"Для блюда «{recipe.title_ru}» не удаётся подобрать порции для приёма "
                f"«{_MEAL_RU[meal]}» при текущем составе семьи. Выберите другое блюдо."
            ],
            diagnostics={
                "request_version": str(request_row.version),
                "base_active_id": str(active.id if active else 0),
                "replacement_targets": ",".join(
                    f"{member_id}={value}" for member_id, value in sorted(targets.items())
                ),
            },
        )

    def set_shopping_check(self, plan_id: int, ingredient_id: int, bought: bool) -> None:
        document = self.get_document(plan_id)
        if not isinstance(document, MenuPlan) or not any(
            item.ingredient_id == ingredient_id
            for item in (
                document.basket_quote.items if document.basket_quote is not None
                else shopping_list_for(document).items
            )
        ):
            raise ValueError("ингредиент отсутствует в покупной части плана")
        with self._session.begin_nested():
            row = self._session.get(ShoppingCheckRow, (plan_id, ingredient_id))
            if row is None:
                row = ShoppingCheckRow(plan_id=plan_id, ingredient_id=ingredient_id, bought=int(bought))
                self._session.add(row)
            else:
                row.bought = int(bought)
            self._session.flush()

    def shopping_checks(self, plan_id: int) -> dict[int, bool]:
        self._plan_row(plan_id)
        return {
            row.ingredient_id: bool(row.bought)
            for row in self._session.scalars(
                select(ShoppingCheckRow).where(ShoppingCheckRow.plan_id == plan_id)
            )
        }

    # -------------------------------------------------------------- внутреннее

    def _evaluate(self, draft: MenuDraft) -> PlanResult:
        request = draft.request_snapshot
        if not self._pricing_enabled:
            draft.price_snapshot = None
            draft.quote = None
            if draft.provenance is not None:
                # «timed_out» здесь — метка остановки по времени, а не итог
                # поиска до бюджета: её нельзя терять при пересохранении
                # черновика, иначе превью покажет «решения нет» вместо таймаута.
                outcome = draft.provenance.budget_search_outcome
                draft.provenance = draft.provenance.model_copy(update={
                    "budget_search_attempted": False,
                    "budget_search_outcome": (
                        "timed_out" if outcome == "timed_out" else "not_attempted"
                    ),
                    "reserve_reason": None,
                })
        history = self._history_recipe_ids(request)
        excluded_ids = set(request.excluded_ingredient_ids) | set(request.menu_excluded_ingredient_ids)
        excluded_ids.update(
            wish.ingredient_id for wish in request.wishes if wish.kind == "exclude"
        )
        missing_exclusions = excluded_ids - draft.excluded_ingredients.keys()
        if missing_exclusions:
            current_ingredients = {item.id: item for item in CatalogService(self._session).list_ingredients()}
            draft.excluded_ingredients.update(_excluded_ingredients(request, current_ingredients))
        ingredients = {
            ingredient_id: ingredient
            for snap in draft.recipe_snapshots for ingredient_id, ingredient in snap.ingredients.items()
        }
        ingredients.update(draft.excluded_ingredients)
        draft.shopping_list = build_shopping_list(
            ingredient_needs(draft.entries), ingredients, request.on_hand,
        )
        if draft.price_snapshot is not None:
            draft.quote = quote(
                draft.shopping_list.needs, draft.price_snapshot, _policy(request), ingredients,
            )
        else:
            draft.quote = None
        draft.validation = validate_menu(draft, request, history)
        draft.issues = [issue.message for issue in draft.validation.issues]
        blocking = [
            issue for issue in draft.validation.issues
            if issue.code not in {
                "price_missing", "price_stale", "home_unconfirmed", "ingredient_data_missing",
            }
        ]
        if blocking:
            if any(issue.code == "empty_slot" for issue in blocking):
                filled = len({
                    (entry.day, entry.meal, entry.meal_index) for entry in draft.entries
                    if entry.recipe_id is not None and entry.portions
                })
                timed_out = (
                    draft.provenance is not None
                    and draft.provenance.budget_search_outcome == "timed_out"
                )
                summary = (
                    f"Расчёт прерван по времени: собрано {filled} из "
                    f"{meals_count_genitive(request.slot_count)}. "
                    f"Это черновик, не готовое меню на {days_word(request.duration_days)}."
                    if timed_out else
                    f"Меню не составлено: заполнено {filled} из "
                    f"{meals_count_genitive(request.slot_count)}. "
                    f"Это черновик, не готовое меню на {days_word(request.duration_days)}."
                )
                catalog = CatalogService(self._session)
                recipes = catalog.list_recipes(status="approved")
                candidates = filter_recipes(
                    recipes, request, {item.id: item for item in catalog.list_ingredients()},
                )
                capacity_reasons, capacity_diagnostics = _week_capacity(
                    request, candidates.by_meal, history,
                )
                if capacity_reasons:
                    tool_reason = _missing_tools_reason(
                        candidates, recipes, request, {item.id: item for item in catalog.list_tools()},
                    )
                    if tool_reason is not None:
                        capacity_reasons.append(tool_reason)
                draft.issues = list(dict.fromkeys([
                    summary, *capacity_reasons,
                    "Для полного периода нужен новый расчёт; принятие этого черновика недоступно.",
                ]))
                if timed_out:
                    draft.issues.append(TIMEOUT_REASON)
                draft.issues.extend(
                    issue.message for issue in blocking
                    if issue.code not in {"empty_slot", "kcal_out_of_range"}
                    and issue.message not in draft.issues
                )
                if draft.quote is not None and draft.quote.budget_status == "over_limit":
                    draft.issues.append(
                        f"Даже этот черновик стоит "
                        f"{Decimal(draft.quote.total_kopecks or 0) / 100:.2f} ₽; "
                        f"бюджет периода — {Decimal(draft.quote.budget_kopecks) / 100:.2f} ₽ "
                        f"и резерв {request.budget_overrun_pct}%."
                    )
                draft.issues = list(dict.fromkeys(draft.issues))
            else:
                draft.issues = [issue.message for issue in blocking]
            status = "timed_out" if (
                any(issue.code == "empty_slot" for issue in blocking)
                and draft.provenance is not None
                and draft.provenance.budget_search_outcome == "timed_out"
            ) else "no_solution_found"
            return PlanResult(
                status=status, draft=draft, reasons=draft.issues,
                diagnostics={
                    **(capacity_diagnostics if any(
                        issue.code == "empty_slot" for issue in blocking
                    ) else {}),
                    "slot_count": str(request.slot_count),
                    "stop_reason": "timed_out" if status == "timed_out" else "no_solution",
                },
            )
        if draft.shopping_list.unresolved:
            return PlanResult(
                status="needs_data", draft=draft,
                reasons=[unresolved_message(ingredients, draft.shopping_list.unresolved)],
            )
        if self._pricing_enabled:
            if request.budget_kopecks is None or request.store_id is None:
                return PlanResult(
                    status="needs_data", draft=draft,
                    reasons=["для расчёта стоимости нужны настоящий бюджет и торговая точка"],
                )
            if (
                draft.price_snapshot is None or draft.quote is None
                or draft.quote.total_kopecks is None
                or any(issue.code in {"price_missing", "price_stale"} for issue in draft.validation.issues)
            ):
                return PlanResult(status="needs_data", draft=draft, reasons=["цены покрыты не полностью"])
        if draft.shopping_list.home_confirmation_pending:
            return PlanResult(
                status="needs_home_confirmation", draft=draft,
                reasons=["подтвердите домашние количества"],
            )
        payload = {
            "request": request.model_dump(mode="json"),
            "recipes": [snap.model_dump(mode="json") for snap in draft.recipe_snapshots],
            "prices": (
                draft.price_snapshot.model_dump(mode="json") if draft.price_snapshot is not None else None
            ),
            "history": history,
            "entries": [entry.model_dump(mode="json") for entry in draft.entries],
            "algorithm_version": str(DEFAULTS["algorithm_version"]),
        }
        provenance = Provenance(
            algorithm_version=str(DEFAULTS["algorithm_version"]), seed=request.seed,
            input_hash=hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
            duration_ms=draft.provenance.duration_ms if draft.provenance else 0,
            mode=draft.provenance.mode if draft.provenance else "manual",
            budget_search_attempted=draft.provenance.budget_search_attempted if draft.provenance else False,
            budget_search_outcome=(
                draft.provenance.budget_search_outcome if draft.provenance else "not_attempted"
            ),
            reserve_reason=draft.provenance.reserve_reason if draft.provenance else None,
        )
        if draft.quote is None or draft.quote.budget_status != "within_allowance":
            provenance.reserve_reason = None
        elif provenance.mode in {"manual", "replacement", "reprice"}:
            provenance.reserve_reason = provenance.reserve_reason or {
                "manual": (
                    "Ручной выбор меню использует резерв; "
                    "автоматический поиск до бюджета не выполнялся."
                ),
                "replacement": (
                    "Ручная замена увеличила покупку сверх бюджета; "
                    "новый поиск до бюджета не выполнялся."
                ),
                "reprice": (
                    "После переоценки того же меню свежими ценами покупка использует резерв; "
                    "новый поиск до исходного бюджета не выполнялся."
                ),
            }[provenance.mode]
        draft.provenance = provenance
        plan = MenuPlan(
            week_key=request.week_key, revision=1, request_snapshot=request,
            recipe_snapshots=draft.recipe_snapshots, price_snapshot=draft.price_snapshot,
            excluded_ingredients=draft.excluded_ingredients,
            shopping_list=draft.shopping_list,
            history_snapshot=[
                f"{offset}:{recipe_id}" for offset, ids in sorted(history.items()) for recipe_id in ids
            ],
            entries=draft.entries, basket_quote=draft.quote, validation=draft.validation,
            provenance=provenance, created_at=datetime.now(UTC),
        )
        return PlanResult(status="ready", plan=plan)

    def _plan_row(self, plan_id: int) -> PlanRow:
        row = self._session.get(PlanRow, plan_id)
        if row is None:
            raise LookupError(f"план id={plan_id} не найден")
        return row

    def _active_row(self, week_request_id: int) -> PlanRow | None:
        return self._session.scalar(select(PlanRow).where(
            PlanRow.week_request_id == week_request_id, PlanRow.is_active == 1,
        ))

    def _week_request_row(self, week_key: str) -> WeekRequestRow:
        row = self._session.scalar(
            select(WeekRequestRow).where(WeekRequestRow.week_key == week_key)
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise LookupError(f"анкета недели {week_key} не найдена")
        return row

    @staticmethod
    def _expected_version(result: PlanResult, expected: int | None) -> int | None:
        if expected is not None:
            return expected
        value = result.diagnostics.get("request_version")
        return int(value) if value is not None else None

    @staticmethod
    def _check_request(row: WeekRequestRow, request: MenuRequest) -> None:
        saved = MenuRequest.model_validate_json(row.document_json)
        if saved.model_dump(exclude={"schema_version"}) != request.model_dump(exclude={"schema_version"}):
            raise ValueError("конфликт версий анкеты: снимок запроса устарел")

    @staticmethod
    def _check_version(row: WeekRequestRow, expected: int | None) -> None:
        if expected is not None and row.version != expected:
            raise ValueError(
                f"конфликт версий анкеты {row.week_key}: ожидалась {expected}, в БД {row.version}"
            )

    def _next_revision(self, week_request_id: int) -> int:
        latest = self._session.scalar(
            select(func.max(PlanRow.revision)).where(PlanRow.week_request_id == week_request_id)
        )
        return int(latest or 0) + 1
