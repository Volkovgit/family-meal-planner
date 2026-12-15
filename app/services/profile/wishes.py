"""Разбор пожеланий недели без LLM: регулярки/шаблоны русского языка.

Распознаются:
- «без X» → WishExclude (X резолвится в ingredient_id);
- «рыба 2 раза на ужин», «X N раз(а) в неделю на <приём>» → WishIngredientMin;
- «борщ в воскресенье» → WishMustServe (день недели → 0..6, понедельник=0).

Не распознанное или неоднозначное возвращается в unresolved — молчаливого
игнорирования нет (06 §4).
"""
from __future__ import annotations

import re
from collections.abc import Callable

from app.log import get_logger
from app.services.contracts import (
    Meal,
    Wish,
    WishExclude,
    WishIngredientMin,
    WishMustServe,
)

log = get_logger(__name__)

IngredientLookup = Callable[[str], "int | None"]
RecipeLookup = Callable[[str], "int | None"]

_MEALS: dict[str, Meal] = {
    "завтрак": "zavtrak",
    "zavtrak": "zavtrak",
    "обед": "obed",
    "obed": "obed",
    "ужин": "uzhin",
    "uzhin": "uzhin",
    "перекус": "perekus",
    "перекусы": "perekus",
}
_MEAL_RE = "|".join(_MEALS)

_DAYS: dict[str, int] = {
    "понедельник": 0,
    "вторник": 1,
    "среду": 2,
    "среда": 2,
    "четверг": 3,
    "пятницу": 4,
    "пятница": 4,
    "субботу": 5,
    "суббота": 5,
    "воскресенье": 6,
}
_DAY_RE = "|".join(sorted(_DAYS, key=len, reverse=True))

_EXCLUDE_RE = re.compile(r"^без\s+(?P<name>.+?)\s*$", re.IGNORECASE)
_MIN_RE = re.compile(
    r"^(?P<name>.+?)\s+(?P<times>\d+)\s+раз(?:а|у)?"
    r"(?:\s+в\s+неделю)?(?:\s+на\s+(?P<meal>" + _MEAL_RE + r"))?\s*$",
    re.IGNORECASE,
)
_MUST_RE = re.compile(
    r"^(?P<name>.+?)\s+в\s+(?P<day>" + _DAY_RE + r")"
    r"(?:\s+на\s+(?P<meal>" + _MEAL_RE + r"))?\s*$",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return text.strip().strip(".,!").strip().lower()


def _parse_line(
    line: str,
    ingredient_lookup: IngredientLookup,
    recipe_lookup: RecipeLookup,
) -> Wish | None:
    m = _EXCLUDE_RE.match(line)
    if m:
        name = _clean(m.group("name"))
        ingredient_id = ingredient_lookup(name)
        if ingredient_id is None:
            return None
        return WishExclude(ingredient_id=ingredient_id)

    m = _MIN_RE.match(line)
    if m:
        name = _clean(m.group("name"))
        meal_s = m.group("meal")
        meal: Meal = _MEALS[_clean(meal_s)] if meal_s else "uzhin"
        ingredient_id = ingredient_lookup(name)
        if ingredient_id is None:
            return None
        return WishIngredientMin(ingredient_group=name, times=int(m.group("times")), meal=meal)

    m = _MUST_RE.match(line)
    if m:
        name = _clean(m.group("name"))
        day = _DAYS[_clean(m.group("day"))]
        meal_s = m.group("meal")
        meal = _MEALS[_clean(meal_s)] if meal_s else "uzhin"
        recipe_id = recipe_lookup(name)
        if recipe_id is None:
            return None
        return WishMustServe(recipe_id=recipe_id, day=day, meal=meal)

    return None


def parse_wishes(
    text: str,
    ingredient_lookup: IngredientLookup,
    recipe_lookup: RecipeLookup,
) -> tuple[list[Wish], list[str]]:
    """Разобрать свободный текст пожеланий построчно/по «;» и «,».

    Возвращает (распознанные пожелания, нераспознанные строки).
    Неоднозначность (lookup вернул None из-за нескольких кандидатов)
    попадает в unresolved.
    """
    wishes: list[Wish] = []
    unresolved: list[str] = []
    for raw in re.split(r"[;,\n]+", text):
        line = _clean(raw)
        if not line:
            continue
        wish = _parse_line(line, ingredient_lookup, recipe_lookup)
        if wish is None:
            unresolved.append(line)
        else:
            wishes.append(wish)
    log.info("пожелания: распознано %s, нераспознано %s", len(wishes), len(unresolved))
    return wishes, unresolved
