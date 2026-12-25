"""CatalogService: хранение и жизненный цикл карточек Recipe, справочники.

Физического удаления нет: только статус hidden (04 §5).

Валидация пустых имён (E2E-07) выполняется на записи, а не в контрактах:
старые снимки и пакеты читаются как есть, но новый мусор в каталог не попадает.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import IngredientRow, RecipeRow, ToolRow
from app.errors import BadInputError
from app.log import get_logger
from app.services.contracts import (
    MEALS,
    Ingredient,
    Meal,
    Recipe,
    Tool,
)
from app.services.recipes.tool_kinds import tool_kind

log = get_logger(__name__)

QUOTA_PER_MEAL = 20
DEFAULT_DEPARTMENT = "прочее"

# Порядок выдачи списка `/recipes` (P2-07): по умолчанию — как в каталоге (по id).
RECIPE_SORTS: tuple[str, ...] = ("id", "kcal", "time", "title")
RECIPE_SORT_LABELS: dict[str, str] = {
    "id": "По порядку каталога",
    "kcal": "Сначала менее калорийные",
    "time": "Сначала быстрые",
    "title": "По названию (А–Я)",
}
RecipeSort = Literal["id", "kcal", "time", "title"]


@dataclass(frozen=True)
class RecipeFilter:
    """Параметры поиска и фильтрации списка рецептов (P2-07).

    Пустые значения не сужают выдачу; `None` в `max_min` — без ограничения по времени.
    `tag` и `diet` принимают строку (совместимость) или несколько значений:
    внутри поля действует OR, между тегом и диетой — AND.
    Неизвестные имена приёма/сортировки нормализуются вызывающим кодом.
    """

    q: str = ""
    meal: Meal | None = None
    max_min: int | None = None
    tag: tuple[str, ...] = ()
    diet: tuple[str, ...] = ()
    sort: RecipeSort = "id"
    liked_ids: frozenset[int] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "tag", _filter_values(self.tag))
        object.__setattr__(self, "diet", _filter_values(self.diet))


def _key(value: str) -> str:
    """Нормализованный ключ для сравнения тегов: регистр, пробелы и «ё» → «е»."""
    return " ".join(value.strip().casefold().replace("ё", "е").split())


def _filter_values(value: str | tuple[str, ...]) -> tuple[str, ...]:
    """Одиночное или множественное значение фильтра → уникальные непустые строки."""
    items = (value,) if isinstance(value, str) else value
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = item.strip()
        key = _key(cleaned)
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return tuple(result)


def _matches(recipe: Recipe, criteria: RecipeFilter) -> bool:
    """Рецепт подходит под текстовый запрос, приём, время, тег и диету."""
    query = _key(criteria.q)
    if query and query not in _key(recipe.title_ru) and query not in _key(recipe.description):
        return False
    if criteria.meal is not None and not recipe.supports_meal(criteria.meal):
        return False
    if criteria.max_min is not None:
        total_min = recipe.metadata.total_min
        # Время не указано — рецепт не гарантированно укладывается в лимит.
        if total_min is None or total_min > criteria.max_min:
            return False
    if criteria.tag:
        wanted_tags = {_key(tag) for tag in criteria.tag}
        if not any(_key(tag) in wanted_tags for tag in recipe.metadata.tags):
            return False
    if criteria.diet:
        wanted_diets = {_key(tag) for tag in criteria.diet}
        if not any(_key(tag) in wanted_diets for tag in recipe.metadata.diet_tags):
            return False
    return not (criteria.liked_ids and recipe.id not in criteria.liked_ids)


def _sort_key(recipe: Recipe, sort: RecipeSort) -> tuple[object, ...]:
    """Ключ сортировки; рецепты без значения (ккал/время) идут в конце, стабильно по id."""
    if sort == "kcal":
        portion = recipe.nutrition.per_portion
        kcal = float(portion.kcal) if portion is not None else None
        return (kcal is None, kcal or 0.0, recipe.id)
    if sort == "time":
        total_min = recipe.metadata.total_min
        return (total_min is None, total_min or 0, recipe.id)
    if sort == "title":
        return (recipe.title_ru.casefold(), recipe.id)
    return (recipe.id,)


def _require_text(value: str, message: str) -> str:
    """Непустое имя после обрезки пробелов или понятная ошибка (E2E-07)."""
    cleaned = (value or "").strip()
    if not cleaned:
        raise BadInputError(message)
    return cleaned


class CatalogService:
    """Операции каталога поверх сессии SQLAlchemy."""

    def __init__(self, session: Session) -> None:
        self._s = session

    def _reference_issues(self, recipe: Recipe) -> list[str]:
        problems: list[str] = []
        for item in recipe.ingredients:
            if self._s.get(IngredientRow, item.ingredient_id) is None:
                problems.append(f"неизвестный ingredient_id:{item.ingredient_id}")
        for tool_id in recipe.tool_ids or []:
            if self._s.get(ToolRow, tool_id) is None:
                problems.append(f"неизвестный tool_id:{tool_id}")
        return problems

    # -------------------------------------------------------- ingredients

    def _clean_ingredient(self, ingredient: Ingredient) -> Ingredient:
        """Пустое имя отклоняется до БД, пустой отдел становится «прочее» (E2E-07)."""
        name = _require_text(ingredient.name, "Укажите название продукта")
        department = ingredient.department.strip() or DEFAULT_DEPARTMENT
        return ingredient.model_copy(update={"name": name, "department": department})

    def add_ingredient(self, ingredient: Ingredient) -> Ingredient:
        ingredient = self._clean_ingredient(ingredient)
        if self._s.get(IngredientRow, ingredient.id) is not None:
            raise ValueError(f"ingredient id={ingredient.id} уже существует")
        duplicate = self._find_ingredient_by_name(ingredient.name)
        if duplicate is not None:
            raise BadInputError(
                f"Продукт «{ingredient.name}» уже есть в каталоге — откройте его карточку."
            )
        row = IngredientRow(id=None, name=ingredient.name, document_json="")
        self._s.add(row)
        self._s.flush()
        stored = ingredient.model_copy(update={"id": row.id})
        row.document_json = stored.model_dump_json()
        log.info("ingredient added id=%s name=%s", row.id, stored.name)
        return stored

    def update_ingredient(self, ingredient: Ingredient) -> Ingredient:
        ingredient = self._clean_ingredient(ingredient)
        row = self._s.get(IngredientRow, ingredient.id)
        if row is None:
            raise LookupError(f"ingredient id={ingredient.id} не найден")
        duplicate = self._find_ingredient_by_name(ingredient.name, exclude_id=ingredient.id)
        if duplicate is not None:
            raise BadInputError(
                f"Продукт «{ingredient.name}» уже есть в каталоге — выберите другое название."
            )
        row.name = ingredient.name
        row.document_json = ingredient.model_dump_json()
        log.info("ingredient updated id=%s", ingredient.id)
        return ingredient

    def _find_ingredient_by_name(self, name: str, exclude_id: int | None = None) -> int | None:
        """id продукта с тем же именем (до UNIQUE-ограничения, E2E-07)."""
        rows = self._s.execute(select(IngredientRow.id, IngredientRow.name)).all()
        target = name.strip().casefold()
        return next(
            (row_id for row_id, row_name in rows
             if row_id != exclude_id and row_name.strip().casefold() == target),
            None,
        )

    def list_ingredients(self) -> list[Ingredient]:
        rows = self._s.scalars(select(IngredientRow).order_by(IngredientRow.id)).all()
        return [Ingredient.model_validate_json(r.document_json) for r in rows]

    # -------------------------------------------------------------- tools

    def add_tool(self, tool: Tool) -> Tool:
        tool_id = _require_text(tool.id, "Укажите идентификатор инструмента")
        name = _require_text(tool.name, "Укажите название инструмента")
        tool = tool.model_copy(update={"id": tool_id, "name": name})
        if self._s.get(ToolRow, tool.id) is not None:
            raise ValueError(f"tool id={tool.id!r} уже существует")
        duplicate = self._find_tool_by_name(tool.name)
        if duplicate is not None:
            raise BadInputError(
                f"Инструмент «{tool.name}» уже есть в справочнике — выберите его из списка."
            )
        # Классификация оборудования/инвентаря — единый источник (E2E-01):
        # даже инструмент из пакета получает `usage` по `tool_kinds`.
        tool = tool.model_copy(update={"usage": tool_kind(tool.id)})
        self._s.add(ToolRow(id=tool.id, name=tool.name, document_json=tool.model_dump_json()))
        log.info("tool added id=%s", tool.id)
        return tool

    def _find_tool_by_name(self, name: str) -> str | None:
        rows = self._s.execute(select(ToolRow.id, ToolRow.name)).all()
        target = name.strip().casefold()
        return next(
            (row_id for row_id, row_name in rows if row_name.strip().casefold() == target),
            None,
        )

    def list_tools(self) -> list[Tool]:
        rows = self._s.scalars(select(ToolRow).order_by(ToolRow.id)).all()
        tools = [Tool.model_validate_json(r.document_json) for r in rows]
        # Справочник всегда подчиняется классификации `tool_kinds` (E2E-01):
        # кнопка «залить справочник» обновляет и старые документы в памяти.
        return [tool.model_copy(update={"usage": tool_kind(tool.id)}) for tool in tools]

    # ------------------------------------------------------------ recipes

    def _clean_recipe(self, recipe: Recipe) -> Recipe:
        """Непустое название и положительная калорийность порции (E2E-07).

        `per_portion=None` допустим: карточка попадает в очередь проверки, но
        пустое название или ноль калорий на порцию при сохранении отклоняются.
        """
        title = _require_text(recipe.title_ru, "Укажите название рецепта")
        nutrition = recipe.nutrition
        if nutrition.per_portion is not None and nutrition.per_portion.kcal <= 0:
            raise BadInputError(
                "Калорийность порции должна быть больше нуля — укажите реальное значение."
            )
        return recipe.model_copy(update={"title_ru": title})

    def add_recipe(self, recipe: Recipe) -> Recipe:
        recipe = self._clean_recipe(recipe)
        recipe = Recipe.model_validate({**recipe.model_dump(), "schema_version": 2})
        problems = recipe.approval_issues() + self._reference_issues(recipe)
        if recipe.status == "approved" and problems:
            recipe = recipe.model_copy(update={"status": "needs_review", "issues": problems})
        existing = self._find_recipe_row(recipe.source.name, recipe.source.source_id)
        if existing is not None:
            raise ValueError(
                f"рецепт {recipe.source.name}/{recipe.source.source_id} уже существует"
            )
        row = RecipeRow(
            id=None,
            source=recipe.source.name,
            source_id=recipe.source.source_id,
            revision=recipe.revision,
            status=recipe.status,
            document_json="",
        )
        self._s.add(row)
        self._s.flush()
        stored = recipe.model_copy(update={"id": row.id})
        row.document_json = stored.model_dump_json()
        log.info("recipe added id=%s status=%s", row.id, stored.status)
        return stored

    def update_recipe(self, recipe: Recipe) -> Recipe:
        recipe = self._clean_recipe(recipe)
        recipe = Recipe.model_validate({**recipe.model_dump(), "schema_version": 2})
        row = self._s.get(RecipeRow, recipe.id)
        if row is None:
            raise LookupError(f"recipe id={recipe.id} не найден")
        if (recipe.source.name, recipe.source.source_id) != (row.source, row.source_id):
            raise ValueError("Нельзя менять source.name/source_id существующего рецепта")
        revision = row.revision + 1
        status = recipe.status
        problems = recipe.approval_issues() + self._reference_issues(recipe)
        if status == "approved" and problems:
            status = "needs_review"
        stored = recipe.model_copy(update={
            "revision": revision, "status": status, "issues": list(dict.fromkeys(problems)),
        })
        row.revision = revision
        row.status = status
        row.document_json = stored.model_dump_json()
        log.info("recipe updated id=%s revision=%s status=%s", recipe.id, revision, status)
        return stored

    def approve_recipe(self, recipe_id: int) -> Recipe:
        recipe = self.get_recipe(recipe_id)
        problems = recipe.approval_issues() + self._reference_issues(recipe)
        if problems:
            raise ValueError(
                f"recipe id={recipe_id} нельзя утвердить: " + "; ".join(problems)
            )
        row = self._s.get(RecipeRow, recipe_id)
        assert row is not None
        stored = recipe.model_copy(update={"status": "approved"})
        row.status = "approved"
        row.document_json = stored.model_dump_json()
        log.info("recipe approved id=%s", recipe_id)
        return stored

    def hide_recipe(self, recipe_id: int) -> Recipe:
        recipe = self.get_recipe(recipe_id)
        row = self._s.get(RecipeRow, recipe_id)
        assert row is not None
        stored = recipe.model_copy(update={"status": "hidden"})
        row.status = "hidden"
        row.document_json = stored.model_dump_json()
        log.info("recipe hidden id=%s", recipe_id)
        return stored

    def get_recipe(self, recipe_id: int) -> Recipe:
        row = self._s.get(RecipeRow, recipe_id)
        if row is None:
            raise LookupError(f"recipe id={recipe_id} не найден")
        return Recipe.model_validate_json(row.document_json)

    def list_recipes(
        self,
        status: str | None = None,
        primary_meal: Meal | None = None,
        criteria: RecipeFilter | None = None,
    ) -> list[Recipe]:
        """Карточки каталога; `criteria` — поиск/фильтр/сортировка для `/recipes` (P2-07)."""
        stmt = select(RecipeRow).order_by(RecipeRow.id)
        if status is not None:
            stmt = stmt.where(RecipeRow.status == status)
        recipes = [Recipe.model_validate_json(r.document_json) for r in self._s.scalars(stmt)]
        if primary_meal is not None:
            recipes = [r for r in recipes if r.metadata.primary_meal == primary_meal]
        if criteria is not None:
            recipes = [r for r in recipes if _matches(r, criteria)]
            if criteria.sort != "id":
                recipes.sort(key=lambda recipe: _sort_key(recipe, criteria.sort))
        return recipes

    def needs_review_queue(self) -> list[Recipe]:
        """Карточки, требующие доработки, с их issues."""
        return self.list_recipes(status="needs_review")

    def stats(self) -> dict[str, object]:
        """Квоты approved по primary_meal (без двойного зачёта) и дефицит."""
        approved = self.list_recipes(status="approved")
        by_meal: dict[str, int] = {m: 0 for m in MEALS}
        synthetic_by_meal: dict[str, int] = {m: 0 for m in MEALS}
        for r in approved:
            if r.metadata.primary_meal in MEALS:
                counts = synthetic_by_meal if r.is_demo else by_meal
                counts.setdefault(r.metadata.primary_meal, 0)
                counts[r.metadata.primary_meal] += 1
        needs_review = len(self.list_recipes(status="needs_review"))
        raw = len(self.list_recipes(status="raw"))
        deficit = {m: max(0, QUOTA_PER_MEAL - count) for m, count in by_meal.items()}
        return {
            "approved_by_meal": by_meal,
            "synthetic_by_meal": synthetic_by_meal,
            "needs_review": needs_review,
            "raw": raw,
            "quota_per_meal": QUOTA_PER_MEAL,
            "deficit": deficit,
        }

    def _find_recipe_row(self, source: str, source_id: str) -> RecipeRow | None:
        stmt = select(RecipeRow).where(
            RecipeRow.source == source, RecipeRow.source_id == source_id
        )
        return self._s.scalars(stmt).first()

