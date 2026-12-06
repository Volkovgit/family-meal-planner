"""CatalogService: хранение и жизненный цикл карточек Recipe, справочники.

Физического удаления нет: только статус hidden (04 §5).
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import IngredientRow, RecipeRow, ToolRow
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

    def add_ingredient(self, ingredient: Ingredient) -> Ingredient:
        if self._s.get(IngredientRow, ingredient.id) is not None:
            raise ValueError(f"ingredient id={ingredient.id} уже существует")
        row = IngredientRow(id=None, name=ingredient.name, document_json="")
        self._s.add(row)
        self._s.flush()
        stored = ingredient.model_copy(update={"id": row.id})
        row.document_json = stored.model_dump_json()
        log.info("ingredient added id=%s name=%s", row.id, stored.name)
        return stored

    def update_ingredient(self, ingredient: Ingredient) -> Ingredient:
        row = self._s.get(IngredientRow, ingredient.id)
        if row is None:
            raise LookupError(f"ingredient id={ingredient.id} не найден")
        row.name = ingredient.name
        row.document_json = ingredient.model_dump_json()
        log.info("ingredient updated id=%s", ingredient.id)
        return ingredient

    def list_ingredients(self) -> list[Ingredient]:
        rows = self._s.scalars(select(IngredientRow).order_by(IngredientRow.id)).all()
        return [Ingredient.model_validate_json(r.document_json) for r in rows]

    # -------------------------------------------------------------- tools

    def add_tool(self, tool: Tool) -> Tool:
        if self._s.get(ToolRow, tool.id) is not None:
            raise ValueError(f"tool id={tool.id!r} уже существует")
        # Классификация оборудования/инвентаря — единый источник (E2E-01):
        # даже инструмент из пакета получает `usage` по `tool_kinds`.
        tool = tool.model_copy(update={"usage": tool_kind(tool.id)})
        self._s.add(ToolRow(id=tool.id, name=tool.name, document_json=tool.model_dump_json()))
        log.info("tool added id=%s", tool.id)
        return tool

    def list_tools(self) -> list[Tool]:
        rows = self._s.scalars(select(ToolRow).order_by(ToolRow.id)).all()
        tools = [Tool.model_validate_json(r.document_json) for r in rows]
        # Справочник всегда подчиняется классификации `tool_kinds` (E2E-01):
        # кнопка «залить справочник» обновляет и старые документы в памяти.
        return [tool.model_copy(update={"usage": tool_kind(tool.id)}) for tool in tools]

    # ------------------------------------------------------------ recipes

    def add_recipe(self, recipe: Recipe) -> Recipe:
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
        self, status: str | None = None, primary_meal: Meal | None = None
    ) -> list[Recipe]:
        stmt = select(RecipeRow).order_by(RecipeRow.id)
        if status is not None:
            stmt = stmt.where(RecipeRow.status == status)
        recipes = [Recipe.model_validate_json(r.document_json) for r in self._s.scalars(stmt)]
        if primary_meal is not None:
            recipes = [r for r in recipes if r.metadata.primary_meal == primary_meal]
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
            if r.metadata.primary_meal is not None:
                counts = synthetic_by_meal if r.is_demo else by_meal
                counts[r.metadata.primary_meal] += 1
        needs_review = len(self.list_recipes(status="needs_review"))
        raw = len(self.list_recipes(status="raw"))
        deficit = {m: max(0, QUOTA_PER_MEAL - by_meal[m]) for m in MEALS}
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

