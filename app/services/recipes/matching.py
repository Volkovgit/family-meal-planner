"""Однозначное сопоставление ингредиентов для всех видов импорта."""
from __future__ import annotations

from collections.abc import Iterable

from app.services.contracts import Ingredient


def ingredient_labels(ingredient: Ingredient) -> set[str]:
    return {label.strip().casefold() for label in (ingredient.name, *ingredient.aliases) if label.strip()}


class IngredientIndex:
    def __init__(self, ingredients: Iterable[Ingredient]) -> None:
        self._labels: dict[str, dict[int, Ingredient]] = {}
        for ingredient in ingredients:
            self.add(ingredient)

    def add(self, ingredient: Ingredient, labels: Iterable[str] = ()) -> None:
        for label in ingredient_labels(ingredient).union(labels):
            self._labels.setdefault(label, {})[ingredient.id] = ingredient

    def match(self, labels: Iterable[str]) -> Ingredient | None:
        matches: dict[int, Ingredient] = {}
        names = [label.strip().casefold() for label in labels if label.strip()]
        for label in names:
            matches.update(self._labels.get(label, {}))
        if len(matches) > 1:
            raise ValueError(f"неоднозначный канонический ингредиент: {', '.join(sorted(names))}")
        return next(iter(matches.values()), None)
