"""Порты (Protocol) между модулями по 01-architecture.

Реализации живут в app/services/<модуль>/ и app/ingestion/.
Генерация работает на готовых снимках без сети; сеть — только в адаптерах
парсера и источника цен.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Protocol

from app.services.contracts import (
    BasketQuote,
    CandidateSet,
    Ingredient,
    IngredientNeed,
    LocationQuery,
    MenuDraft,
    MenuPlan,
    MenuRequest,
    PriceObservation,
    PriceSnapshot,
    QuotePolicy,
    RawRecipe,
    Recipe,
    SourceArtifact,
    StoreContext,
    StoreProduct,
    ValidationResult,
)


class RecipeParser(Protocol):
    """Адаптер источника рецептов (например food.ru)."""

    def parse(self, artifact: SourceArtifact) -> RawRecipe: ...


class PriceSource(Protocol):
    """Источник магазинов и цен (MCP «Ленты» либо ручной ввод)."""

    async def resolve_stores(self, location: LocationQuery) -> list[StoreContext]: ...

    async def search(self, store: StoreContext, query: str) -> list[StoreProduct]: ...

    async def observe(
        self, store: StoreContext, product: StoreProduct, loyalty: bool
    ) -> PriceObservation: ...


class RecipeFilter(Protocol):
    def __call__(self, recipes: list[Recipe], request: MenuRequest) -> CandidateSet: ...


class Quoter(Protocol):
    def __call__(
        self,
        needs: list[IngredientNeed],
        prices: PriceSnapshot,
        policy: QuotePolicy,
        ingredients: dict[int, Ingredient],
        as_of: date | None = None,
    ) -> BasketQuote: ...


class MenuValidator(Protocol):
    def __call__(
        self, menu: MenuDraft | MenuPlan, request: MenuRequest
    ) -> ValidationResult: ...


class PdfRenderer(Protocol):
    def __call__(self, menu: MenuDraft | MenuPlan, path: Path) -> Path: ...
