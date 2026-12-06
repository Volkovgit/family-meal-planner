"""Модели ScrapedRecipe: формат JSON сборщика (спека ch. 6).

Не зависит от app.* и playwright: модели можно читать и проверять офлайн.
Количества хранятся строками (исходный текст остаётся в *_text), неизвестное —
None, никогда не 0.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SectionRef(_Model):
    slug: str
    title: str | None = None
    url: str


class IngredientLine(_Model):
    name: str
    quantity_text: str | None = None
    quantity: str | None = None
    unit: str | None = None


class Step(_Model):
    number: int
    text: str


class NutritionSourceText(_Model):
    calories: str | None = None
    protein: str | None = None
    fat: str | None = None
    carbs: str | None = None
    fiber: str | None = None


class Nutrition(_Model):
    basis: str = "per_100g"
    calories_kcal: str | None = None
    protein_g: str | None = None
    fat_g: str | None = None
    carbs_g: str | None = None
    fiber_g: str | None = None
    source_text: NutritionSourceText = Field(default_factory=NutritionSourceText)


class Servings(_Model):
    min: str | None = None
    max: str | None = None
    base: str | None = None
    unit_text: str | None = None
    source_text: str | None = None


class Timing(_Model):
    prep_min: int | None = None
    cook_min: int | None = None
    total_min: int | None = None


class TagRef(_Model):
    name: str
    url: str | None = None


class RecipeTags(_Model):
    site: list[TagRef] = Field(default_factory=list)
    category: str | None = None
    collections: list[TagRef] = Field(default_factory=list)
    breadcrumbs: list[str] = Field(default_factory=list)
    all: list[str] = Field(default_factory=list)


class RecipeImageRef(_Model):
    source_url: str | None = None
    local_path: str | None = None
    width: int | None = None
    height: int | None = None


class Rating(_Model):
    value: str | None = None
    count: int | None = None


class ScrapedRecipe(_Model):
    schema_version: int = 1
    source: str = "vkusvill"
    source_id: str
    slug: str
    url: str
    section: SectionRef
    fetched_at: str
    content_hash: str
    title: str
    description: str = ""
    author: str | None = None
    published_at: str | None = None
    timing: Timing = Field(default_factory=Timing)
    servings: Servings = Field(default_factory=Servings)
    ingredients: list[IngredientLine] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)
    nutrition: Nutrition = Field(default_factory=Nutrition)
    tags: RecipeTags = Field(default_factory=RecipeTags)
    image: RecipeImageRef | None = None
    rating: Rating | None = None
    issues: list[str] = Field(default_factory=list)
