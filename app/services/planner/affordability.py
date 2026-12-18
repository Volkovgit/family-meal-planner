"""Эвристика дешевизны блюд без расчёта цен (P2-01).

По `requirements/README.md` бюджет и цены — отдельный явно вызываемый модуль,
а основной планировщик работает без цен. Для режима «эконом» нужна оценка
«стоимости» рецепта по составу, а не по прайсу. Модуль даёт детерминированную
`cost_tier`: 0 — простое и недорогое, 1 — среднее, 2 — дорогое/сложное.

Признаки (осознанно грубые, только для ранжирования и мягкого отбора):
- «дорогие» продукты по названию/группе: орехи и семечки, говядина/телятина,
  лосось/тунец/морепродукты, сыры, экзотические ягоды/фрукты (черешня, ананас),
  дорогие специи/соусы (кумин, карри, каджун, тако, бальзамик, ваниль, соевый
  соус, имбирь);
- «дешёвая основа» по названию: крупы, макароны, картофель, лук, морковь,
  капуста, яйца, курица, бобовые, овощи, хлеб (отдел в данных слишком
  разнородный, чтобы по нему судить о цене);
- число ингредиентов: 7+ — сложное блюдо.

Ничего не кэшируется и не сохраняется в контрактах: оценка зависит только от
рецепта и справочника ингредиентов. Цены (`PriceSnapshot`) не используются.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.services.contracts import Ingredient, Recipe

# Уровни стоимости: 0 — эконом, 1 — среднее, 2 — дорогое. Любая категория
# только ранжирует, но в режиме "economy" дорогие (>= EXPENSIVE_TIER) исключаются.
ECONOMY_TIER = 1
EXPENSIVE_TIER = 2

# Группы-отделы, где продукты почти всегда дорогие. Отдел «мясо-рыба» сюда не
# входит: в данных там бывает и недорогое куриное филе — название важнее отдела.
EXPENSIVE_GROUPS: tuple[str, ...] = (
    "орехи", "орехи-семена", "орехи и семена", "nuts",
)

# Регулярные выражения по нормализованному названию продукта (casefold, «ё» → «е»).
# Границы слов — чтобы «мускатный орех» не считался орехами, а «сырок» — сыром.
_EXPENSIVE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(re.compile(pattern) for pattern in (
    # Орехи и семена (миндаль, грецкий орех, фундук, кешью, фисташки, арахис…).
    # «Мускатный орех» и «орех» в составе приправы — не сюда: это дешёвые специи.
    r"\b(миндал\w*|грецк\w*|кешью|фисташк\w*|фундук|кедров\w*|"
    r"макадами\w*|пекан|арахис\w*)\b",
    # Красное мясо и субпродукты класса «дорого».
    r"\b(говядин\w*|говяж\w*|телятин\w*|баранин\w*|ягнятин\w*|язык\w*)\b",
    # Рыба и морепродукты дорогих видов.
    r"\b(лосос\w*|семг\w*|форел\w*|тунец|тунц\w*|креветк\w*|кальмар\w*|"
    r"осьминог\w*|морепродукт\w*|палтус\w*|кета|горбуш\w*)\b",
    # Сыры (включая твёрдые/плавленые/рикотту/моцареллу/чеддер/пармезан).
    r"\bсыр(а|у|ом|е|ы|ов|ик|ный|ная|ное|ные|ного|ной|ных|ную)?\b",
    r"\b(чеддер\w*|пармезан\w*|моцарелл\w*|рикотт\w*|боккончин\w*)\w*",
    # Экзотические/сезонно дорогие ягоды и фрукты.
    r"\b(черешн\w*|ананас\w*|авокадо|спарж\w*|кейл)\b",
    # Концентрированные специи/соусы и экзотика.
    r"\b(кумин\w*|карри|куркум\w*|кайенск\w*|халапеньо|серрано|тако|"
    r"каджун\w*|бальзамическ\w*|ваниль\w*|имбир\w*|соевый соус)\b",
    # Дорогие деликатесы/консервы.
    r"\b(чоризо|прошутто|пармск\w*|трюфел\w*|икра)\b",
))

_CHEAP_PATTERNS: tuple[re.Pattern[str], ...] = tuple(re.compile(pattern) for pattern in (
    r"\b(круп\w*|греч\w*|рис\w*|овсян\w*|овес\w*|пшен\w*|булгур\w*|перлов\w*|"
    r"макарон\w*|спагетти|лапш\w*|паст[аы]|мук\w*)\b",
    r"\b(картофел\w*|картошк\w*|лук\w*|морков\w*|капуст\w*|свекл\w*|кабачк\w*|"
    r"баклажан\w*|помидор\w*|томат\w*|огурец|огурц\w*)\b",
    r"\b(яйц\w*|курин\w*|куриц\w*|курица|бедр\w*|грудк\w*)\b",
    r"\b(фасол\w*|чечевиц\w*|горох\w*|горошек|нут|тофу)\b",
    r"\b(хлеб\w*|булк\w*|батон\w*)\b",
    r"\b(соль|вода|укроп\w*|петрушк\w*|зелен\w*)\b",
))

def _norm(value: str) -> str:
    return value.strip().casefold().replace("ё", "е")


def _is_expensive(ingredient: Ingredient | None, name_fallback: str = "") -> bool:
    name = _norm(ingredient.name if ingredient is not None else name_fallback)
    if not name:
        return False
    if any(pattern.search(name) for pattern in _EXPENSIVE_PATTERNS):
        return True
    if ingredient is None:
        return False
    return _norm(ingredient.department) in EXPENSIVE_GROUPS


def _is_cheap_base(ingredient: Ingredient | None, name_fallback: str = "") -> bool:
    """Дешёвая основа определяется по названию: отделы слишком разнородны."""
    name = _norm(ingredient.name if ingredient is not None else name_fallback)
    if not name:
        return False
    return any(pattern.search(name) for pattern in _CHEAP_PATTERNS)


@dataclass(frozen=True)
class CostEstimate:
    """Оценка «стоимости» рецепта без цен.

    `tier`: 0 — эконом, 1 — среднее, 2 — дорогое; `expensive_ingredients` —
    названия продуктов, которые дали высокий уровень (для объяснения/тестов).
    """

    tier: int
    expensive_ingredients: tuple[str, ...]
    ingredient_count: int

    @property
    def is_economy(self) -> bool:
        return self.tier <= ECONOMY_TIER

    @property
    def is_expensive(self) -> bool:
        return self.tier >= EXPENSIVE_TIER


def estimate_cost(
    recipe: Recipe, ingredients: dict[int, Ingredient] | None = None,
) -> CostEstimate:
    """Эвристическая оценка стоимости рецепта по составу (без цен).

    Уровень 2 ставится, если в составе есть хотя бы один «дорогой» продукт
    (миндаль, говядина, лосось, сыр, экзотика): такие блюда исключаются в
    режиме «эконом». Уровень 0 — не более 6 ингредиентов и есть дешёвая основа
    без дорогих продуктов. Остальное — 1 (среднее).
    """
    seen: set[int] = set()
    expensive: list[str] = []
    have_cheap_base = False
    count = 0
    for item in recipe.ingredients:
        if item.ingredient_id in seen:
            continue
        seen.add(item.ingredient_id)
        count += 1
        ingredient = ingredients.get(item.ingredient_id) if ingredients is not None else None
        if _is_expensive(ingredient):
            expensive.append(ingredient.name if ingredient is not None else str(item.ingredient_id))
            continue
        if _is_cheap_base(ingredient):
            have_cheap_base = True
    if expensive:
        return CostEstimate(tier=EXPENSIVE_TIER, expensive_ingredients=tuple(expensive),
                            ingredient_count=count)
    if have_cheap_base and count <= 6:
        return CostEstimate(tier=0, expensive_ingredients=(), ingredient_count=count)
    return CostEstimate(tier=1, expensive_ingredients=(), ingredient_count=count)


def cost_tier(
    recipe: Recipe, ingredients: dict[int, Ingredient] | None = None,
) -> int:
    """Уровень стоимости рецепта: 0 — эконом, 1 — среднее, 2 — дорогое."""
    return estimate_cost(recipe, ingredients).tier


def is_expensive_recipe(
    recipe: Recipe, ingredients: dict[int, Ingredient] | None = None,
) -> bool:
    """True, если рецепт содержит «дорогие» продукты или сложный (уровень 2)."""
    return estimate_cost(recipe, ingredients).is_expensive


def expensive_ingredient_names(
    recipe: Recipe, ingredients: dict[int, Ingredient] | None = None,
) -> list[str]:
    """Названия «дорогих» продуктов рецепта (для подсказки в интерфейсе)."""
    return list(estimate_cost(recipe, ingredients).expensive_ingredients)


def economy_ranking(
    recipes: Iterable[Recipe], ingredients: dict[int, Ingredient] | None = None,
) -> dict[int, int]:
    """Карта `recipe.id -> tier` для ранжирования в поиске."""
    return {recipe.id: cost_tier(recipe, ingredients) for recipe in recipes}
