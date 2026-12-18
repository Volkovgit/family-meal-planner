"""Мягкие предпочтения расширенной анкеты (P2-02): время, сложность, острота, ПП, духовка.

Спека 06 (простой поток меню) прямо говорит, что время готовки не является
жёстким параметром подбора. Поэтому все оценки модуля — эвристики только для
ранжирования и мягкого отбора: они не исключают рецепты из каталога навсегда
и не делают выдачу пустой (ослабление — в `search._prefer_candidates`).

Признаки осознанно простые и детерминированные, без цен и сети:
- сложность — по `metadata.total_min`, числу шагов и числу продуктов;
- «острое» — по названию блюда, тегам и названиям продуктов (чили, кайенский
  перец, халапеньо, карри, тако и т.п.);
- «лёгкое/ПП» — по калорийности на 100 г (или на порцию) и отсутствию явно
  «тяжёлых» продуктов (сахар, майонез, сливки, сгущёнка, шоколад);
- «с духовкой» — по инструменту `oven` или тегу «запечённые».
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from app.services.contracts import Difficulty, Ingredient, Recipe

# Порядок уровней сложности: используется для сравнения «проще/сложнее».
DIFFICULTY_ORDER: dict[Difficulty, int] = {"easy": 0, "medium": 1, "hard": 2}


@dataclass(frozen=True)
class MenuPreset:
    """Пресет настроек `/start` (P2-02): значения полей формы одним набором.

    `values` — пары «имя поля формы → значение»: сервер подставляет их при
    `GET /start?preset=<key>` (работает без JavaScript), а `forms.js` — при
    клике по чипу (без перезагрузки). Новых серверных сущностей нет.
    """

    key: str
    label: str
    hint: str
    values: Mapping[str, str]


# Пресеты: «Семейное / Экономное / Детское / ПП» из бэклога и рыночного
# исследования + «Быстрое» и «Без духовки» (время/духовка). Значения — ровно
# те, что принимают поля формы `/start`.
MENU_PRESETS: dict[str, MenuPreset] = {
    "family": MenuPreset(
        key="family",
        label="🍞 Семейное",
        hint="Семейное: без дополнительных ограничений — любой бюджет, любое время и сложность.",
        values={
            "budget_mode": "any", "max_total_min": "", "difficulty": "",
            "cook_servings": "", "exclude_spicy": "", "prefer_light": "", "avoid_oven": "",
        },
    ),
    "economy": MenuPreset(
        key="economy",
        label="💰 Экономное",
        hint="Экономное: недорогие блюда из привычных продуктов, до 45 минут.",
        values={
            "budget_mode": "economy", "max_total_min": "45", "difficulty": "medium",
            "cook_servings": "", "exclude_spicy": "", "prefer_light": "", "avoid_oven": "",
        },
    ),
    "kids": MenuPreset(
        key="kids",
        label="🧒 Детское",
        hint="Детское: без острых блюд, только простые блюда до 45 минут.",
        values={
            "budget_mode": "any", "max_total_min": "45", "difficulty": "easy",
            "cook_servings": "", "exclude_spicy": "1", "prefer_light": "", "avoid_oven": "",
        },
    ),
    "pp": MenuPreset(
        key="pp",
        label="🥗 ПП",
        hint="ПП: лёгкие блюда умеренной калорийности, без острого, до 45 минут.",
        values={
            "budget_mode": "any", "max_total_min": "45", "difficulty": "medium",
            "cook_servings": "", "exclude_spicy": "", "prefer_light": "1", "avoid_oven": "",
        },
    ),
    "quick": MenuPreset(
        key="quick",
        label="⏱️ Быстрое",
        hint="Быстрое: до 30 минут, только простые блюда.",
        values={
            "budget_mode": "any", "max_total_min": "30", "difficulty": "easy",
            "cook_servings": "", "exclude_spicy": "", "prefer_light": "", "avoid_oven": "",
        },
    ),
    "no_oven": MenuPreset(
        key="no_oven",
        label="🚫🔥 Без духовки",
        hint="Без духовки: блюда, которым духовка не нужна.",
        values={
            "budget_mode": "any", "max_total_min": "", "difficulty": "",
            "cook_servings": "", "exclude_spicy": "", "prefer_light": "", "avoid_oven": "1",
        },
    ),
}

# Порог «лёгкого» блюда: медиана демо-каталога ~105 ккал/100 г.
LIGHT_KCAL_PER_100G = Decimal(130)
LIGHT_KCAL_PER_PORTION = Decimal(300)

_SPICY_PATTERN = re.compile(
    r"\b(чили|кайен\w*|халапеньо|серрано|табаско|васаби|остр\w*|пепперони|"
    r"карри|тако|харисс\w*|шрирач\w*)\b",
    re.IGNORECASE,
)
_HEAVY_PATTERN = re.compile(
    r"\b(сахар\w*|майонез\w*|сливк\w*|сгущ\w*|шоколад\w*|карамел\w*|чипс\w*)\b",
    re.IGNORECASE,
)


def recipe_difficulty(recipe: Recipe) -> Difficulty:
    """Эвристическая сложность блюда по времени, шагам и числу продуктов.

    Баллы: неизвестное время или 31–60 минут — +1, больше часа — +2;
    шагов 7–8 — +1, больше 8 — +2; продуктов больше 10 — +1.
    0 баллов — «easy», 1–2 — «medium», 3 и больше — «hard».
    """
    points = 0
    total = recipe.metadata.total_min
    if total is None:
        points += 1
    elif total > 60:
        points += 2
    elif total > 30:
        points += 1
    steps = len(recipe.steps)
    if steps > 8:
        points += 2
    elif steps > 6:
        points += 1
    if len(recipe.ingredients) > 10:
        points += 1
    if points >= 3:
        return "hard"
    if points >= 1:
        return "medium"
    return "easy"


def is_spicy(recipe: Recipe, ingredients: Mapping[int, Ingredient] | None = None) -> bool:
    """Эвристика «мягкое/острое»: название блюда, теги и названия продуктов."""
    texts = [recipe.title_ru, *recipe.metadata.tags]
    if ingredients is not None:
        for item in recipe.ingredients:
            ingredient = ingredients.get(item.ingredient_id)
            if ingredient is not None:
                texts.append(ingredient.name)
    return any(_SPICY_PATTERN.search(text) for text in texts)


def is_light(
    recipe: Recipe, ingredients: Mapping[int, Ingredient] | None = None,
) -> bool:
    """ПП-эвристика: умеренная калорийность и без явно «тяжёлых» продуктов."""
    per_100g = recipe.nutrition.per_100g
    per_portion = recipe.nutrition.per_portion
    if per_100g is not None and per_100g.kcal > LIGHT_KCAL_PER_100G:
        return False
    if per_100g is None and per_portion is not None and per_portion.kcal > LIGHT_KCAL_PER_PORTION:
        return False
    if ingredients is not None:
        for item in recipe.ingredients:
            ingredient = ingredients.get(item.ingredient_id)
            if ingredient is not None and _HEAVY_PATTERN.search(ingredient.name):
                return False
    return True


def is_oven_recipe(recipe: Recipe) -> bool:
    """Блюдо требует духовки: инструмент `oven` или тег «запечённые»/«духовка»."""
    if "oven" in (recipe.tool_ids or []):
        return True
    return any(
        tag.strip().casefold().startswith(("запеч", "духовк")) for tag in recipe.metadata.tags
    )
