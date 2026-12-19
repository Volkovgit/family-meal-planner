"""Pydantic-контракты документов по 02-data-schemas (редакция 3).

Рецепты используют schema_version=2 с чтением версии 1;
анкеты и меню — версию 3 с чтением 1/2; остальные документы каталога — версию 1.
Инструменты (`Tool`) — версия 2 с чтением версии 1 (поле `usage`).
Количества — Decimal (в JSON сериализуются строками). Неизвестное — None,
никогда не ноль и не догадка.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import ClassVar, Literal, overload
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from app.errors import BadInputError

SCHEMA_VERSION: Literal[1] = 1

Unit = Literal["g", "ml", "pcs"]
Meal = Literal["zavtrak", "obed", "uzhin", "priem", "perekus"]
# Эвристический режим «эконом» без расчёта цен (P2-01): не путать с бюджетом в рублях.
BudgetMode = Literal["any", "economy"]
# Оценка сложности блюда (P2-02): "easy" — простое, "medium" — среднее, "hard" — сложное.
Difficulty = Literal["easy", "medium", "hard"]
MAIN_MEALS: tuple[Meal, ...] = ("zavtrak", "obed", "uzhin")
SNACK_MEAL: Meal = "perekus"
ALL_MEALS: tuple[Meal, ...] = (*MAIN_MEALS, "priem", SNACK_MEAL)
# Для обратной совместимости `MEALS` — только основные приёмы.
MEALS: tuple[Meal, ...] = MAIN_MEALS
SNACK_KCAL_SHARE_PCT: int = 10
MEAL_LABELS: dict[Meal, str] = {
    "zavtrak": "Завтрак",
    "obed": "Обед",
    "uzhin": "Ужин",
    "priem": "Дополнительный приём",
    "perekus": "Перекус",
}

FeedbackSlot = Literal["zavtrak", "obed", "uzhin", "perekus"]
FeedbackScope = Literal["any", "zavtrak", "obed", "uzhin", "perekus"]
FEEDBACK_SLOTS: tuple[FeedbackSlot, ...] = ("zavtrak", "obed", "uzhin", "perekus")
FEEDBACK_SCOPES: tuple[FeedbackScope, ...] = ("any", *FEEDBACK_SLOTS)


class SlotSpecs(Sequence[tuple[Meal, int]]):
    """Слоты дня: кортеж-совместимый вызов и сравнение со списком.

    Основной код читает `request.slot_specs` как последовательность, часть
    доработок вызывает `request.slot_specs()`; обе формы возвращают один и тот
    же детерминированный порядок ролей и индексов.
    """

    def __init__(self, items: Iterable[tuple[Meal, int]]) -> None:
        self._items = tuple(items)

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[tuple[Meal, int]]:
        return iter(self._items)

    @overload
    def __getitem__(self, index: int) -> tuple[Meal, int]: ...

    @overload
    def __getitem__(self, index: slice) -> SlotSpecs: ...

    def __getitem__(self, index: int | slice) -> tuple[Meal, int] | SlotSpecs:
        if isinstance(index, slice):
            return SlotSpecs(self._items[index])
        return self._items[index]

    def __call__(self) -> SlotSpecs:
        return self

    def __eq__(self, other: object) -> bool:
        if isinstance(other, SlotSpecs):
            return self._items == other._items
        if isinstance(other, (list, tuple)):
            return list(self._items) == list(other)
        return False

    def __hash__(self) -> int:
        return hash(self._items)

    def __repr__(self) -> str:
        return repr(self._items)

Dec = Decimal


class Doc(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    _schema_versions: ClassVar[tuple[int, ...]] = (1,)
    _unique_collections: ClassVar[tuple[tuple[str, str], ...]] = (
        ("members", "id"), ("on_hand", "ingredient_id"), ("ingredients", "ingredient_id"),
    )

    @field_validator("*", mode="before")
    @classmethod
    def _schema_version(cls, value: object, info: ValidationInfo) -> object:
        if info.field_name == "schema_version" and (
            type(value) is not int or value not in cls._schema_versions
        ):
            raise ValueError(f"schema_version должен быть целым числом из {cls._schema_versions}")
        if info.field_name == "kcal_tolerance_pct" and (type(value) is not int or value != 5):
            raise ValueError("kcal_tolerance_pct должен быть целым числом 5")
        return value

    @field_validator("*")
    @classmethod
    def _utc_timestamp(cls, value: object) -> object:
        if isinstance(value, datetime):
            if value.utcoffset() is None:
                raise ValueError("timestamp требует UTC offset")
            return value.astimezone(UTC)
        return value

    @model_validator(mode="after")
    def _unique_collection_ids(self) -> Doc:
        for field, key in self._unique_collections:
            items = getattr(self, field, None)
            if isinstance(items, list):
                ids = [getattr(item, key) for item in items]
                if len(ids) != len(set(ids)):
                    raise ValueError(f"{field}: повторяющиеся {key}")
        return self


class VersionedMenuDoc(Doc):
    _schema_versions: ClassVar[tuple[int, ...]] = (1, 2)
    schema_version: Literal[1, 2] = 2


class VersionedPeriodDoc(Doc):
    _schema_versions: ClassVar[tuple[int, ...]] = (1, 2, 3)
    schema_version: Literal[1, 2, 3] = 3


class MenuPeriod(Doc):
    start_date: date
    duration_days: Literal[7, 31] = 7

    @property
    def end_date(self) -> date:
        return self.start_date + timedelta(days=self.duration_days - 1)

    @property
    def slot_count(self) -> int:
        return self.duration_days * len(MEALS)

    @property
    def key(self) -> str:
        if self.duration_days == 7 and self.start_date.weekday() == 0:
            year, week, _ = self.start_date.isocalendar()
            return f"{year}-W{week:02d}"
        return f"{self.start_date.isoformat()}-P{self.duration_days}"

    @classmethod
    def from_key(cls, key: str) -> MenuPeriod:
        """Разобрать ключ периода; кривой ключ — понятный текст, а не ошибка Python (E2E-05)."""
        message = "Ключ периода должен быть вида 2026-W49 или 2026-01-05-P7"
        if re.fullmatch(r"\d{4}-W\d{2}", key):
            year, week = (int(part) for part in key.split("-W"))
            if not 1 <= week <= 53:
                raise BadInputError(message)
            try:
                start = date.fromisocalendar(year, week, 1)
            except ValueError:
                raise BadInputError(message) from None
            return cls(start_date=start)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}-P\d+", key):
            start_text, duration = key.rsplit("-P", 1)
            try:
                start = date.fromisoformat(start_text)
            except ValueError:
                raise BadInputError(message) from None
            if int(duration) not in (7, 31):
                raise BadInputError(message)
            return cls.model_validate({"start_date": start, "duration_days": int(duration)})
        raise BadInputError(message)

    def day_date(self, day: int) -> date:
        if not 0 <= day < self.duration_days:
            raise ValueError("номер дня вне периода меню")
        return self.start_date + timedelta(days=day)

    def day_label(self, day: int) -> str:
        value = self.day_date(day)
        weekday = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")[value.weekday()]
        return f"{weekday} {value:%d.%m.%Y}"


# ---------------------------------------------------------------- Ingredient


class Nutrients(Doc):
    kcal: Dec = Field(ge=0)
    protein_g: Dec | None = Field(default=None, ge=0)
    fat_g: Dec | None = Field(default=None, ge=0)
    carbs_g: Dec | None = Field(default=None, ge=0)

    def scaled(self, factor: Dec) -> Nutrients:
        return Nutrients(
            kcal=self.kcal * factor,
            protein_g=self.protein_g * factor if self.protein_g is not None else None,
            fat_g=self.fat_g * factor if self.fat_g is not None else None,
            carbs_g=self.carbs_g * factor if self.carbs_g is not None else None,
        )

    def plus(self, other: Nutrients) -> Nutrients:
        return Nutrients(
            kcal=self.kcal + other.kcal,
            protein_g=self.protein_g + other.protein_g
            if self.protein_g is not None and other.protein_g is not None else None,
            fat_g=self.fat_g + other.fat_g
            if self.fat_g is not None and other.fat_g is not None else None,
            carbs_g=self.carbs_g + other.carbs_g
            if self.carbs_g is not None and other.carbs_g is not None else None,
        )


class PurchasePolicy(Doc):
    kind: Literal["buy", "not_purchased"] = "buy"
    reason: str | None = None  # обязательна для not_purchased

    @model_validator(mode="after")
    def _reason_required(self) -> PurchasePolicy:
        if self.kind == "not_purchased" and not self.reason:
            raise ValueError("not_purchased требует явной причины")
        return self


class Ingredient(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    id: int
    name: str
    unit: Unit
    department: str  # группа покупок: хлеб-выпечка, овощи-фрукты, ...
    aliases: list[str] = Field(default_factory=list)
    allergens: list[str] = Field(default_factory=list)
    composition_reviewed: bool = False
    purchase_policy: PurchasePolicy = Field(default_factory=PurchasePolicy)
    nutrition_per_100g: Nutrients | None = None
    density_g_per_ml: Dec | None = Field(default=None, gt=0)
    grams_per_piece: Dec | None = Field(default=None, gt=0)
    source_notes: str | None = None


class Tool(Doc):
    """Инструмент справочника кухни (E2E-01).

    `usage` отделяет оборудование (выбирается в анкете) от базового инвентаря
    (доступен всегда). Поле добавлено в версии 2; документы версии 1 без него
    читаются как `"equipment"`. `kind` — прежняя совместимость, не используется
    для отбора рецептов.
    """

    _schema_versions: ClassVar[tuple[int, ...]] = (1, 2)
    schema_version: Literal[1, 2] = 2
    id: str  # oven, stove, pot, pan, blender, ...
    name: str
    kind: Literal["appliance", "utensil"]
    usage: Literal["equipment", "inventory"] = "equipment"


# ------------------------------------------------------------------- Recipe


class SourceRef(Doc):
    name: str  # food_ru, manual, ...
    source_id: str
    url: str | None = None
    fetched_at: datetime | None = None
    content_hash: str | None = None
    parser_version: str | None = None
    raw_ref: str | None = None  # путь к исходному RawRecipe/артефакту


class RecipeIngredient(Doc):
    ingredient_id: int
    quantity: Dec = Field(gt=0)  # на весь базовый рецепт, в unit ингредиента
    unit: Unit
    original_display: str | None = None
    grams_for_nutrition: Dec | None = Field(default=None, gt=0)


class RecipeImage(Doc):
    """Основное фото рецепта: ссылка на источник и локальная копия."""

    source_url: str | None = None
    local_path: str | None = None
    alt: str | None = None


class RecipeNutrition(Doc):
    per_100g: Nutrients | None = None  # готовое съедобное блюдо
    per_portion: Nutrients | None = None  # стандартная порция готового блюда
    precision: Literal["source", "estimated", "manual", "unknown"] = "unknown"
    source_notes: str | None = None


class RecipeMetadata(Doc):
    primary_meal: Meal | None = None
    meal_types: list[Meal] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    total_min: int | None = Field(default=None, gt=0)
    active_min: int | None = Field(default=None, gt=0)
    allergens: list[str] = Field(default_factory=list)
    diet_tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _primary_in_meal_types(self) -> RecipeMetadata:
        if self.primary_meal is not None and self.primary_meal not in self.meal_types:
            raise ValueError("primary_meal должен входить в meal_types")
        if self.active_min is not None and self.total_min is not None and self.active_min > self.total_min:
            raise ValueError("active_min не может превышать total_min")
        return self


class PortionRules(Doc):
    min: Dec = Field(gt=0)
    max: Dec = Field(gt=0)
    step: Dec = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> PortionRules:
        if self.min > self.max:
            raise ValueError("portion_rules: min > max")
        return self


class ScaleRules(Doc):
    scalable: bool
    min: Dec = Field(gt=0)
    max: Dec = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> ScaleRules:
        if self.min > self.max:
            raise ValueError("scale_rules: min > max")
        return self


class ManualOverride(Doc):
    field: str
    basis: str  # основание поправки
    date: date


class Recipe(Doc):
    _schema_versions: ClassVar[tuple[int, ...]] = (1, 2)
    schema_version: Literal[1, 2] = 2
    id: int = 0
    revision: int = Field(default=1, gt=0)
    status: Literal["raw", "needs_review", "approved", "hidden"] = "needs_review"
    title_ru: str
    description: str = ""
    image: RecipeImage | None = None
    source: SourceRef = Field(default_factory=lambda: SourceRef(name="manual", source_id=str(uuid4())))
    ingredients: list[RecipeIngredient] = Field(default_factory=list)
    tool_ids: list[str] | None = None  # None — неизвестно; [] — проверено, не нужны
    steps: list[str] = Field(default_factory=list)
    base_servings: Dec | None = Field(default=None, gt=0)
    portion_weight_g: Dec | None = Field(default=None, gt=0)
    nutrition: RecipeNutrition = Field(default_factory=RecipeNutrition)
    metadata: RecipeMetadata = Field(default_factory=RecipeMetadata)
    portion_rules: PortionRules | None = None
    scale_rules: ScaleRules | None = None
    issues: list[str] = Field(default_factory=list)
    import_warnings: list[str] = Field(default_factory=list)
    manual_overrides: list[ManualOverride] = Field(default_factory=list)

    @property
    def meals(self) -> Sequence[Meal]:
        """Без классификации рецепт доступен для любого приёма пищи."""
        return self.metadata.meal_types or MEALS

    def supports_meal(self, meal: Meal) -> bool:
        """Совместимость рецепта с ролью слота, включая дополнительные приёмы и перекусы."""
        meal_types = self.metadata.meal_types
        if not meal_types:
            return True
        if meal in MEALS:
            return meal in meal_types
        if meal == "priem":
            return bool(set(meal_types) & set(MEALS))
        return "perekus" in meal_types or bool(set(meal_types) & set(MEALS))

    @property
    def supported_meals(self) -> list[Meal]:
        """Все роли слотов меню, с которыми совместим рецепт."""
        return [meal for meal in MEAL_LABELS if self.supports_meal(meal)]

    @property
    def is_demo(self) -> bool:
        """Синтетическая карточка, не предназначенная для питания."""
        return (
            self.source.source_id.casefold().startswith("demo-")
            or "synthetic" in (self.nutrition.source_notes or "").casefold()
            or self.source.name.casefold() in {"synthetic", "demo"}
        )

    def approval_issues(self) -> list[str]:
        """Список причин, мешающих статусу approved (пустой = можно утверждать)."""
        problems: list[str] = []
        if not self.title_ru.strip():
            problems.append("нет названия")
        if not self.ingredients:
            problems.append("нет ингредиентов")
        if not self.steps or any(not step.strip() for step in self.steps):
            problems.append("нет шагов")
        if self.base_servings is None:
            problems.append("неизвестно число базовых порций")
        if self.nutrition.per_portion is None:
            problems.append("нужна калорийность на порцию")
        elif self.nutrition.per_portion.kcal <= 0:
            problems.append("kcal на порцию должен быть > 0")
        if (
            self.nutrition.per_100g is not None
            and self.nutrition.per_portion is not None
            and self.portion_weight_g is not None
        ):
            factor = self.portion_weight_g / Decimal(100)
            for name in Nutrients.model_fields:
                per_100g = getattr(self.nutrition.per_100g, name)
                actual = getattr(self.nutrition.per_portion, name)
                if per_100g is None or actual is None:
                    continue
                expected = per_100g * factor
                # Source values may independently round each printed last decimal place.
                # Manual/estimated calculations allow only relative Decimal arithmetic noise.
                if self.nutrition.precision == "source":
                    tolerance = (
                        Decimal(10) ** actual.as_tuple().exponent
                        + factor * Decimal(10) ** per_100g.as_tuple().exponent
                    ) / 2
                else:
                    tolerance = max(Decimal(1), expected) * Decimal("0.00000001")
                if abs(actual - expected) > tolerance:
                    problems.append(f"КБЖУ {name} не согласовано с portion_weight_g")
        if any(re.search(
            r"\d+(?:[.,]\d+)?\s*(?:кг|г|гр|мг|мл|л|шт|стакан\w*|"
            r"(?:кило)?грамм\w*|миллилитр\w*|литр\w*|штук\w*|"
            r"(?:ст|ч)\.?\s*л\.?|(?:столов\w*|чайн\w*)\s+лож\w*|яйц\w*|яиц)\b",
            step, re.IGNORECASE,
        ) for step in self.steps):
            problems.append("абсолютное количество ингредиента в шагах требует review")
        if self.issues:
            problems.extend(self.issues)
        return problems


# ------------------------------------------------------------- MenuRequest


class Member(Doc):
    id: str
    label: str
    kcal_target: Dec = Field(gt=0)


class OnHandItem(Doc):
    ingredient_id: int
    enough: bool
    confirmed_for_qty: Dec | None = Field(default=None, gt=0)
    unit: Unit


class Coordinates(Doc):
    latitude: Dec = Field(ge=-90, le=90)
    longitude: Dec = Field(ge=-180, le=180)


class LocationQuery(Doc):
    address: str | None = None
    coordinates: Coordinates | None = None

    @model_validator(mode="after")
    def _address_or_coords(self) -> LocationQuery:
        if not (self.address and self.address.strip()) and self.coordinates is None:
            raise ValueError("нужен адрес или координаты")
        return self


class WishIngredientMin(Doc):
    kind: Literal["ingredient_min"] = "ingredient_min"
    ingredient_group: str
    times: int = Field(gt=0)
    meal: Meal


class WishExclude(Doc):
    kind: Literal["exclude"] = "exclude"
    ingredient_id: int


class WishMustServe(Doc):
    kind: Literal["must_serve"] = "must_serve"
    recipe_id: int
    day: int = Field(ge=0, le=30)
    meal: Meal


Wish = WishIngredientMin | WishExclude | WishMustServe


class MenuRequest(VersionedPeriodDoc, MenuPeriod):
    week_key: str  # стабильный ключ хранения; даты определяются только MenuPeriod
    shopping_date: date
    members: list[Member] = Field(min_length=1)
    meals: list[Meal] = Field(default_factory=lambda: list(MAIN_MEALS))
    meals_per_day: int = Field(default=3, ge=3, le=6)
    snacks_per_day: int = Field(default=0, ge=0, le=3)
    snack_max_kcal: Dec | None = Field(default=None, gt=0)
    budget_kopecks: int | None = Field(default=None, gt=0)
    # Режим «эконом» — эвристика по составу рецепта, цены не требуются.
    # Необязательное поле с дефолтом: старые снимки без него читаются как "any".
    budget_mode: BudgetMode = "any"
    # P2-02: необязательные мягкие предпочтения расширенной анкеты `/start`.
    # Все поля с дефолтами — старые снимки (v1/v2/v3) читаются без изменений,
    # schema_version не повышается; пустые значения дают прежнюю генерацию.
    max_total_min: int | None = Field(default=None, gt=0, le=1440)
    difficulty: Difficulty | None = None
    cook_servings: int | None = Field(default=None, gt=0, le=50)
    exclude_spicy: bool = False
    prefer_light: bool = False
    avoid_oven: bool = False
    # P2-03: «Готовить на два дня» — намеренный повтор: обед, ужин и
    # дополнительные приёмы/перекусы дня N+1 повторяют день N (завтрак
    # каждый день свой). Дефолт False — старые снимки читаются как прежде.
    cook_two_days: bool = False
    budget_overrun_pct: int = Field(default=15, ge=0, le=15)
    kcal_tolerance_pct: Literal[5] = 5
    meal_split_pct: dict[Meal, int] = Field(
        default_factory=lambda: {"zavtrak": 30, "obed": 40, "uzhin": 30}  # type: ignore[arg-type]
    )
    allergen_exclusions: list[str] = Field(default_factory=list)
    excluded_ingredient_ids: list[int] = Field(default_factory=list)
    menu_excluded_ingredient_ids: list[int] = Field(default_factory=list)
    desired_ingredient_ids: list[int] = Field(default_factory=list)
    dislikes: list[int] = Field(default_factory=list)  # ingredient_id, мягкое
    liked_recipe_ids: list[int] = Field(default_factory=list)
    disliked_recipe_ids: list[int] = Field(default_factory=list)
    liked_recipe_ids_by_slot: dict[FeedbackSlot, list[int]] = Field(default_factory=dict)
    disliked_recipe_ids_by_slot: dict[FeedbackSlot, list[int]] = Field(default_factory=dict)
    diet: str | None = None
    restrictions_answered: bool = False
    available_tool_ids: list[str] = Field(default_factory=list)
    tools_answered: bool = False
    no_repeat_days: int = Field(default=4, ge=2, le=14)
    wishes: list[Wish] = Field(default_factory=list)
    manual_wishes: list[Wish] | None = None  # None: старый снимок без разделения условий
    wishes_freeform: str = ""
    unresolved_wishes: list[str] = Field(default_factory=list)
    unresolved_wishes_acknowledged: bool = False
    on_hand: list[OnHandItem] = Field(default_factory=list)
    location_query: LocationQuery | None = None
    store_id: int | None = None
    loyalty_card_enabled: bool = True
    seed: int = 42

    @model_validator(mode="before")
    @classmethod
    def _read_period(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        key = payload.get("week_key")
        if "start_date" not in payload and isinstance(key, str):
            period = MenuPeriod.from_key(key)
            payload["start_date"] = period.start_date
            payload.setdefault("duration_days", period.duration_days)
        period = MenuPeriod.model_validate({
            name: payload[name] for name in ("start_date", "duration_days") if name in payload
        })
        if key is not None and key != period.key:
            raise ValueError("ключ меню не соответствует дате начала и длительности")
        payload["week_key"] = period.key
        return payload

    @model_validator(mode="after")
    def _wish_days_in_period(self) -> MenuRequest:
        for wish in [*self.wishes, *(self.manual_wishes or [])]:
            if isinstance(wish, WishMustServe) and wish.day >= self.duration_days:
                raise ValueError("день обязательного блюда вне периода меню")
        return self

    @field_validator("liked_recipe_ids_by_slot", "disliked_recipe_ids_by_slot")
    @classmethod
    def _slot_recipe_ids_positive(
        cls, value: dict[FeedbackSlot, list[int]],
    ) -> dict[FeedbackSlot, list[int]]:
        for slot, recipe_ids in value.items():
            if any(recipe_id <= 0 for recipe_id in recipe_ids):
                raise ValueError(f"{slot}: идентификаторы рецептов должны быть положительными")
        return value

    @model_validator(mode="after")
    def _meal_split_sums_100(self) -> MenuRequest:
        if len(self.meals) != len(MAIN_MEALS) or set(self.meals) != set(MAIN_MEALS):
            raise ValueError("meals должен содержать все три приёма ровно по одному разу")
        if set(self.meal_split_pct) != set(MAIN_MEALS) or any(
            v <= 0 for v in self.meal_split_pct.values()
        ):
            raise ValueError("meal_split_pct требует все три положительные доли")
        if sum(self.meal_split_pct.values()) != 100:
            raise ValueError("meal_split_pct должен давать ровно 100")
        return self

    @model_validator(mode="after")
    def _snacks_within_daily_target(self) -> MenuRequest:
        if self.snacks_per_day > 0 and self.snack_max_kcal is not None:
            snack_total = self.snacks_per_day * self.snack_max_kcal
            for member in self.members:
                if snack_total >= member.kcal_target:
                    raise ValueError(
                        f"калории перекусов ({snack_total:f} ккал) должны быть меньше "
                        f"суточной цели участника {member.id} ({member.kcal_target:f} ккал)"
                    )
        return self

    @property
    def slot_specs(self) -> SlotSpecs:
        """Порядок ролей и индексов слотов одного дня.

        Без дополнительных приёмов совпадает с классической схемой
        «завтрак, обед, ужин, перекусы…».
        """
        specs: list[tuple[Meal, int]] = [("zavtrak", 0), ("obed", 0)]
        specs.extend(("priem", index) for index in range(self.meals_per_day - 3))
        specs.append(("uzhin", 0))
        specs.extend(("perekus", index) for index in range(self.snacks_per_day))
        return SlotSpecs(specs)

    @property
    def slots_per_day(self) -> int:
        return self.meals_per_day + self.snacks_per_day

    @property
    def slot_count(self) -> int:
        return self.duration_days * self.slots_per_day

    @property
    def slot_roles(self) -> list[Meal]:
        """Уникальные роли слотов в порядке их появления в дне."""
        return list(dict.fromkeys(meal for meal, _ in self.slot_specs()))

    def slot_label(self, meal: Meal, index: int = 0) -> str:
        """Русская подпись слота с номером дополнительного приёма или перекуса."""
        if meal == "priem":
            return f"{MEAL_LABELS[meal]} {index + 1}"
        if meal == "perekus":
            return f"{MEAL_LABELS[meal]} {index + 1}"
        return MEAL_LABELS[meal]

    def planned_days(self) -> list[int]:
        """Дни, которые подбираются отдельно (P2-03).

        Без «готовить на два дня» — все дни периода. С флагом день N+1
        (`N` нечётный) не подбирается, а повторяет предыдущий: возвращаются
        только дни-источники 0, 2, 4, … Следующий после последнего день-источник
        (например, при 7 днях это день 6) — тоже повтор, а не новый подбор.
        """
        days = list(range(self.duration_days))
        if not self.cook_two_days:
            return days
        return [day for day in days if day % 2 == 0]

    @property
    def repeats_previous_day(self) -> bool:
        """True, если в меню есть дни-повторы (источник — `planned_days`)."""
        return len(self.planned_days()) < self.duration_days

    def snack_kcal_cap(self) -> Decimal | None:
        """Явный лимит ккал перекуса, если задан (иначе доля распределяется поиском)."""
        return self.snack_max_kcal

    def snack_share_kcal(self, member: Member) -> Decimal:
        """Доля одного перекуса без явного лимита: 10% суточной цели участника."""
        return member.kcal_target * Decimal(SNACK_KCAL_SHARE_PCT) / Decimal(100)

    def slot_kcal_target(self, member: Member, meal: Meal) -> Decimal:
        """Целевая калорийность участника на один слот указанной роли."""
        if meal == "perekus":
            if self.snack_max_kcal is not None:
                return self.snack_max_kcal
            return self.snack_share_kcal(member)
        if self.snack_max_kcal is not None:
            snacks_kcal = self.snacks_per_day * self.snack_max_kcal
        else:
            snacks_kcal = self.snacks_per_day * self.snack_share_kcal(member)
        remaining = member.kcal_target - snacks_kcal
        if self.meals_per_day == 3:
            return remaining * self.meal_split_pct[meal] / 100
        return remaining / self.meals_per_day

    def validate_for_generation(self) -> list[str]:
        """Причины, по которым запрос неполный (пустой список = годен)."""
        problems: list[str] = []
        if not self.restrictions_answered:
            problems.append("не получен явный ответ об ограничениях питания")
        if not self.tools_answered:
            problems.append("не получен явный ответ о доступных инструментах")
        if self.unresolved_wishes and not self.unresolved_wishes_acknowledged:
            problems.append("есть неразобранные пожелания без явного решения")
        return problems

    def validate_for_pricing(self) -> list[str]:
        """Отдельные предпосылки необязательного расчёта стоимости."""
        problems: list[str] = []
        if self.budget_kopecks is None:
            problems.append("не задан бюджет для расчёта стоимости")
        if self.store_id is None:
            problems.append("не выбрана торговая точка")
        return problems


# ------------------------------------------------------------------- Prices


class StoreContext(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    id: int
    chain: str
    external_store_id: str
    address: str
    coordinates: Coordinates | None = None
    distance_km: Dec | None = Field(default=None, ge=0)
    channel: str  # например offline / delivery
    timezone: str = "Europe/Moscow"
    resolution_source: str  # mcp / manual
    resolved_at: datetime


class StoreProduct(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    sku: str
    name: str
    unit: Unit
    sale_kind: Literal["pack", "weighed"]
    pack_qty: Dec | None = Field(default=None, gt=0)  # для pack
    price_basis_qty: Dec | None = Field(default=None, gt=0)  # база цены развеса
    min_qty: Dec | None = Field(default=None, gt=0)  # минимум развеса
    step_qty: Dec | None = Field(default=None, gt=0)  # шаг развеса
    composition: str | None = None
    attributes: dict[str, str] = Field(default_factory=dict)
    allergens: list[str] = Field(default_factory=list)
    diet_tags: list[str] = Field(default_factory=list)
    composition_reviewed: bool = False

    @model_validator(mode="after")
    def _pack_fields(self) -> StoreProduct:
        if self.sale_kind == "pack" and self.pack_qty is None:
            raise ValueError("pack требует pack_qty")
        if self.sale_kind == "weighed" and (
            self.price_basis_qty is None or self.min_qty is None or self.step_qty is None
        ):
            raise ValueError("weighed требует price_basis_qty, min_qty, step_qty")
        return self


class PriceObservation(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    store_id: int
    sku: str
    observed_at: datetime
    valid_until: date | None = None
    source: Literal["mcp", "manual"]
    price_kopecks: int = Field(ge=0)
    price_kind: Literal["loyalty", "regular", "manual"]
    loyalty_applicable: bool
    conditions: str | None = None
    available: bool = True
    applicability_confirmed: bool = True
    product_snapshot: StoreProduct | None = None
    idempotency_key: str

    @model_validator(mode="after")
    def _snapshot_identity(self) -> PriceObservation:
        if self.product_snapshot is not None and self.product_snapshot.sku != self.sku:
            raise ValueError("product_snapshot.sku не совпадает с sku наблюдения")
        return self


class IngredientMapping(Doc):
    ingredient_id: int
    store_id: int
    sku: str
    status: Literal["candidate", "confirmed", "rejected"]


class PriceSnapshot(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    id: str  # hash содержимого
    as_of: datetime
    shopping_date: date
    max_age_days: int = Field(default=7, ge=0)
    store_context: StoreContext
    loyalty_card_enabled: bool = True
    observations: list[PriceObservation] = Field(default_factory=list)
    mappings: list[IngredientMapping] = Field(default_factory=list)
    missing: list[int] = Field(default_factory=list)  # ingredient_id без цены
    stale: list[int] = Field(default_factory=list)  # ingredient_id с устаревшей ценой


# ------------------------------------------------------------------ Shopping


class QuotePolicy(Doc):
    budget_kopecks: int = Field(gt=0)
    budget_overrun_pct: int = Field(default=15, ge=0, le=15)
    on_hand: list[OnHandItem] = Field(default_factory=list)
    allergen_exclusions: list[str] = Field(default_factory=list)
    excluded_ingredient_ids: list[int] = Field(default_factory=list)
    diet: str | None = None
    loyalty_card_enabled: bool = True


class QuoteItem(Doc):
    ingredient_id: int
    sku: str
    name: str
    department: str
    unit: Unit
    needed_qty: Dec
    purchase_qty: Dec
    package_count: int
    sale_kind: Literal["pack", "weighed"]
    leftover_qty: Dec
    cost_kopecks: int
    observation_id: str | None = None
    price_kind: Literal["loyalty", "regular", "manual"]
    product_snapshot: StoreProduct | None = None


class HomeItem(Doc):
    ingredient_id: int
    needed_qty: Dec
    unit: Unit
    confirmed_for_qty: Dec | None = None
    confirmation_status: Literal["confirmed", "pending", "outdated"]


class NotPurchasedItem(Doc):
    ingredient_id: int
    needed_qty: Dec
    unit: Unit
    reason: str


class IngredientNeed(Doc):
    """Суммарная потребность меню в ингредиенте (после масштабирования)."""

    ingredient_id: int
    quantity: Dec = Field(ge=0)
    unit: Unit


class ShoppingItem(IngredientNeed):
    name: str
    department: str


class ShoppingList(Doc):
    """Количество продуктов без подбора SKU, фасовок и стоимости."""

    schema_version: Literal[1] = SCHEMA_VERSION
    needs: list[IngredientNeed] = Field(default_factory=list)
    items: list[ShoppingItem] = Field(default_factory=list)
    home_items: list[HomeItem] = Field(default_factory=list)
    not_purchased: list[NotPurchasedItem] = Field(default_factory=list)
    unresolved: list[int] = Field(default_factory=list)

    @property
    def home_confirmation_pending(self) -> bool:
        return any(item.confirmation_status != "confirmed" for item in self.home_items)


class BasketQuote(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    items: list[QuoteItem] = Field(default_factory=list)
    home_items: list[HomeItem] = Field(default_factory=list)
    not_purchased: list[NotPurchasedItem] = Field(default_factory=list)
    known_total_kopecks: int = 0
    total_kopecks: int | None = None
    budget_kopecks: int
    limit_kopecks: int
    overrun_kopecks: int = 0
    budget_status: Literal["within_budget", "within_allowance", "over_limit", "unknown"]
    missing: list[int] = Field(default_factory=list)
    stale: list[int] = Field(default_factory=list)
    home_confirmation_pending: bool = False
    price_snapshot_id: str | None = None
    calculation_version: str = "1"


# ------------------------------------------------------------- MenuDraft/Plan


class Portion(Doc):
    member_id: str
    servings: Dec = Field(gt=0)
    weight_g: Dec | None = Field(default=None, gt=0)
    nutrients: Nutrients


class MenuEntryIngredient(Doc):
    ingredient_id: int
    quantity: Dec = Field(gt=0)  # уже умножено на recipe_scale
    unit: Unit


class MenuEntry(Doc):
    day: int = Field(ge=0, le=30)
    meal: Meal
    slot_index: int = Field(default=0, ge=0, le=3)
    meal_index: int = Field(default=0, ge=0, le=3)
    recipe_id: int | None = None  # None только в черновике
    recipe_revision: int | None = None
    recipe_scale: Dec | None = Field(default=None, gt=0)
    cooked_servings: Dec | None = Field(default=None, gt=0)
    unused_servings: Dec | None = Field(default=None, ge=0)
    portions: list[Portion] | None = None
    ingredients: list[MenuEntryIngredient] = Field(default_factory=list)
    total_min: int | None = Field(default=None, gt=0)
    active_min: int | None = Field(default=None, gt=0)

    @model_validator(mode="before")
    @classmethod
    def _sync_slot_indices(cls, value: object) -> object:
        """Синхронизировать `slot_index` и `meal_index` для совместимости снимков."""
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        if "meal_index" not in payload and "slot_index" in payload:
            payload["meal_index"] = payload["slot_index"]
        elif "slot_index" not in payload and "meal_index" in payload:
            payload["slot_index"] = payload["meal_index"]
        return payload

    @model_validator(mode="after")
    def _indices_match(self) -> MenuEntry:
        if self.slot_index != self.meal_index:
            raise ValueError("slot_index и meal_index должны совпадать")
        return self


def _entry_slot_index(entry: MenuEntry) -> int:
    """Индекс слота записи с учётом снимков, созданных через model_construct."""
    if entry.slot_index == 0 and entry.meal_index != 0:
        return entry.meal_index
    return entry.slot_index


class ValidationIssue(Doc):
    code: str
    message: str
    day: int | None = None
    meal: Meal | None = None
    member_id: str | None = None


class ValidationResult(Doc):
    ok: bool
    issues: list[ValidationIssue] = Field(default_factory=list)


BudgetSearchOutcome = Literal["not_attempted", "found", "not_found", "timed_out", "needs_data"]


class Provenance(Doc):
    algorithm_version: str
    seed: int
    input_hash: str
    duration_ms: int = 0
    mode: Literal["search", "manual", "replacement", "reprice", "unknown"] = "unknown"
    budget_search_attempted: bool | None = None
    budget_search_outcome: BudgetSearchOutcome | None = None
    reserve_reason: str | None = None
    # Исходная ревизия для замены: база «было» в блоке «Что изменилось» (P0-03).
    base_plan_id: int | None = None


class RecipeSnapshot(Doc):
    recipe: Recipe
    ingredients: dict[int, Ingredient] = Field(default_factory=dict)
    tools: dict[str, Tool] = Field(default_factory=dict)


class MenuDraft(VersionedPeriodDoc):
    kind: Literal["draft"] = "draft"
    request_snapshot: MenuRequest
    entries: list[MenuEntry] = Field(default_factory=list)  # до slot_count слотов
    recipe_snapshots: list[RecipeSnapshot] = Field(default_factory=list)
    excluded_ingredients: dict[int, Ingredient] = Field(default_factory=dict)
    shopping_list: ShoppingList | None = None  # None только у старых или ещё не рассчитанных снимков
    price_snapshot: PriceSnapshot | None = None
    quote: BasketQuote | None = None
    issues: list[str] = Field(default_factory=list)
    validation: ValidationResult | None = None
    provenance: Provenance | None = None

    @model_validator(mode="after")
    def _period_slots(self) -> MenuDraft:
        if any(entry.day >= self.request_snapshot.duration_days for entry in self.entries):
            raise ValueError("номер дня вне периода меню")
        slot_keys = {(entry.day, entry.meal, _entry_slot_index(entry)) for entry in self.entries}
        if len(slot_keys) != len(self.entries):
            raise ValueError("повторяются слоты меню")
        return self


class MenuPlan(VersionedPeriodDoc):
    kind: Literal["plan"] = "plan"
    week_key: str
    revision: int = Field(gt=0)
    request_snapshot: MenuRequest
    recipe_snapshots: list[RecipeSnapshot] = Field(default_factory=list)
    excluded_ingredients: dict[int, Ingredient] = Field(default_factory=dict)
    shopping_list: ShoppingList | None = None  # старые снимки восстанавливаются без записи в БД
    price_snapshot: PriceSnapshot | None = None
    history_snapshot: list[str] = Field(default_factory=list)  # recipe_id прошлых окон
    entries: list[MenuEntry]
    basket_quote: BasketQuote | None = None
    validation: ValidationResult
    provenance: Provenance
    created_at: datetime

    @model_validator(mode="after")
    def _complete_period(self) -> MenuPlan:
        request = self.request_snapshot
        expected = {
            (day, meal, slot_index)
            for day in range(request.duration_days)
            for meal, slot_index in request.slot_specs
        }
        if self.week_key != request.week_key:
            raise ValueError("ключ плана не соответствует периоду запроса")
        if len(self.entries) != request.slot_count or {
            (entry.day, entry.meal, _entry_slot_index(entry)) for entry in self.entries
        } != expected:
            raise ValueError(f"в плане должно быть ровно {request.slot_count} уникальных приёмов")
        return self


PlanStatus = Literal[
    "ready", "needs_home_confirmation", "needs_confirmation", "needs_data", "no_solution_found",
    "timed_out", "invalid_request",
]


class PlanResult(Doc):
    status: PlanStatus
    plan: MenuPlan | None = None
    draft: MenuDraft | None = None
    reasons: list[str] = Field(default_factory=list)
    diagnostics: dict[str, str] = Field(default_factory=dict)


# --------------------------------------------------------------- Ingestion


class SourceArtifact(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    source: str
    source_id: str
    url: str
    fetched_at: datetime
    content_hash: str
    parser_version: str
    content_type: str | None = None
    http_status: int | None = None
    local_path: str


class IngredientRaw(Doc):
    name: str
    quantity_text: str | None = None
    unit_text: str | None = None
    grams_equivalent_text: str | None = None
    optional: bool = False
    group: str | None = None
    original_display: str | None = None


class ToolsRaw(Doc):
    names: list[str] | None = None  # None — источник не сообщает инструменты
    mention: str | None = None  # где явно упомянуты


class NutritionRaw(Doc):
    values: Nutrients
    basis: Literal[
        "per_100g_raw", "per_100g_cooked", "per_portion", "per_recipe", "unknown"
    ] = "unknown"
    basis_text: str | None = None
    reference_mass_g: Dec | None = Field(default=None, gt=0)
    reference_servings: Dec | None = Field(default=None, gt=0)


class MetadataRaw(Doc):
    meal_hints: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    total_min_raw: str | None = None
    active_min_raw: str | None = None
    allergens_raw: list[str] = Field(default_factory=list)
    diet_hints: list[str] = Field(default_factory=list)


class RawRecipe(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    source: str
    source_id: str
    url: str | None = None
    fetched_at: datetime | None = None
    content_hash: str | None = None
    parser_version: str | None = None
    artifact_path: str | None = None
    title_ru: str | None = None
    description: str = ""
    ingredients_raw: list[IngredientRaw] = Field(default_factory=list)
    tools_raw: ToolsRaw = Field(default_factory=ToolsRaw)
    steps_raw: list[str] = Field(default_factory=list)
    servings_raw: str | None = None
    cooked_yield_g_raw: str | None = None
    portion_weight_g_raw: str | None = None
    nutrition_raw: list[NutritionRaw] = Field(default_factory=list)
    metadata_raw: MetadataRaw = Field(default_factory=MetadataRaw)
    issues: list[str] = Field(default_factory=list)


# --------------------------------------------------------- Planner helpers


class ExclusionReason(Doc):
    recipe_id: int
    reason: str  # tool_missing:oven, allergen:..., excluded_ingredient:..., ...


class CandidateSet(Doc):
    """Результат фильтрации каталога по ответам опроса."""

    by_meal: dict[Meal, list[Recipe]] = Field(default_factory=dict)
    excluded: list[ExclusionReason] = Field(default_factory=list)

    def total(self) -> int:
        return sum(len(v) for v in self.by_meal.values())


# --------------------------------------------------------------- FamilyProfile
class FamilyProfile(Doc):
    schema_version: Literal[1] = SCHEMA_VERSION
    members: list[Member] = Field(default_factory=list)
    allergen_exclusions: list[str] = Field(default_factory=list)
    excluded_ingredient_ids: list[int] = Field(default_factory=list)
    dislikes: list[int] = Field(default_factory=list)
    diet: str | None = None
    restrictions_answered: bool = False
    available_tool_ids: list[str] = Field(default_factory=list)
    tools_answered: bool = False
    no_repeat_days: int = Field(default=4, ge=2, le=14)
    location_query: LocationQuery | None = None
    store_id: int | None = None
    loyalty_card_enabled: bool = True
