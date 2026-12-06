"""Перенос проверенных Recipe со справочниками без привязки к ID чужой БД."""
from __future__ import annotations

from typing import ClassVar, Literal, Self

from pydantic import Field, model_validator
from sqlalchemy.orm import Session

from app.log import get_logger
from app.services.contracts import Doc, Ingredient, Recipe, RecipeIngredient, Tool
from app.services.recipes.matching import IngredientIndex, ingredient_labels
from app.services.recipes.service import CatalogService

log = get_logger(__name__)


class CatalogBundle(Doc):
    _unique_collections: ClassVar[tuple[tuple[str, str], ...]] = (
        ("ingredients", "id"), ("tools", "id"),
    )
    schema_version: Literal[1] = 1
    ingredients: list[Ingredient] = Field(default_factory=list)
    tools: list[Tool] = Field(default_factory=list)
    recipes: list[Recipe] = Field(default_factory=list)

    @model_validator(mode="after")
    def references(self) -> Self:
        ingredient_ids = {item.id for item in self.ingredients}
        tool_ids = {item.id for item in self.tools}
        sources = {(item.source.name, item.source.source_id) for item in self.recipes}
        if len(sources) != len(self.recipes):
            raise ValueError("повторяющийся источник рецепта в пакете")
        for recipe in self.recipes:
            if not recipe.source.content_hash:
                raise ValueError(f"{recipe.title_ru}: нужен content_hash проверенного исходника")
            if any(item.ingredient_id not in ingredient_ids for item in recipe.ingredients):
                raise ValueError(f"{recipe.title_ru}: ингредиент отсутствует в пакете")
            if any(tool_id not in tool_ids for tool_id in recipe.tool_ids or []):
                raise ValueError(f"{recipe.title_ru}: инструмент отсутствует в пакете")
        return self




def _ingredients(recipe: Recipe, ids: dict[int, int]) -> list[RecipeIngredient]:
    combined: dict[int, RecipeIngredient] = {}
    for item in recipe.ingredients:
        canonical_id = ids[item.ingredient_id]
        previous = combined.get(canonical_id)
        if previous is None:
            combined[canonical_id] = item.model_copy(update={"ingredient_id": canonical_id})
            continue
        if previous.unit != item.unit:
            raise ValueError(f"{recipe.title_ru}: разные единицы одного ингредиента; нужна явная конверсия")
        displays = [text for text in (previous.original_display, item.original_display) if text]
        combined[canonical_id] = previous.model_copy(update={
            "quantity": previous.quantity + item.quantity,
            "original_display": "; ".join(displays) or None,
            "grams_for_nutrition": (
                previous.grams_for_nutrition + item.grams_for_nutrition
                if previous.grams_for_nutrition is not None and item.grams_for_nutrition is not None else None
            ),
        })
    return list(combined.values())


def import_bundle(session: Session, bundle: CatalogBundle) -> dict[str, int]:
    """Весь пакет атомарен. Совпавший hash сохраняет любые пользовательские поправки."""
    bundle = CatalogBundle.model_validate(bundle.model_dump())
    catalog = CatalogService(session)
    counts = {"ingredients_added": 0, "tools_added": 0, "recipes_added": 0, "recipes_noop": 0}
    try:
        with session.begin_nested():
            index = IngredientIndex(catalog.list_ingredients())
            ids: dict[int, int] = {}
            for ingredient in bundle.ingredients:
                labels = ingredient_labels(ingredient)
                stored = index.match(labels)
                if stored is None:
                    stored = catalog.add_ingredient(ingredient.model_copy(update={"id": 0}))
                    counts["ingredients_added"] += 1
                index.add(stored, labels)
                ids[ingredient.id] = stored.id
            tools = {item.id: item for item in catalog.list_tools()}
            for tool in bundle.tools:
                existing_tool = tools.get(tool.id)
                if existing_tool is None:
                    catalog.add_tool(tool)
                    tools[tool.id] = tool
                    counts["tools_added"] += 1
                elif existing_tool.kind != tool.kind:
                    raise ValueError(f"конфликт типа инструмента: {tool.id}")
            existing = {(item.source.name, item.source.source_id): item for item in catalog.list_recipes()}
            for recipe in bundle.recipes:
                identity = (recipe.source.name, recipe.source.source_id)
                previous = existing.get(identity)
                if previous is not None:
                    if previous.source.content_hash != recipe.source.content_hash:
                        raise ValueError(
                            f"{recipe.title_ru}: исходник изменился; "
                            "импортируйте RawRecipe и проверьте ревизию"
                        )
                    counts["recipes_noop"] += 1
                    continue
                prepared = Recipe.model_validate({
                    **recipe.model_dump(), "id": 0, "revision": 1,
                    "ingredients": [item.model_dump() for item in _ingredients(recipe, ids)],
                    "status": "needs_review" if recipe.status == "approved" else recipe.status,
                })
                stored_recipe = catalog.add_recipe(prepared)
                if recipe.status == "approved":
                    stored_recipe = catalog.approve_recipe(stored_recipe.id)
                existing[identity] = stored_recipe
                counts["recipes_added"] += 1
    except Exception:
        log.exception("Импорт пакета каталога отменён; изменения пакета не сохранены")
        raise
    log.info("Пакет каталога импортирован: %s", counts)
    return counts
