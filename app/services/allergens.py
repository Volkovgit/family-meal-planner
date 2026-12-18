"""Нормализация аллергенов к кодам каталога (P0-01).

Фильтр рецептов, валидация меню и расчёт корзины сравнивают коды
(`milk`, `eggs`, `tree_nuts`, …), а пользователь вводит русские названия
(«молоко», «орехи», «лактоза»). Модуль — единый словарь синонимов.

Неизвестные значения не отбрасываются молча: `normalize_allergen` возвращает
`None`, `unresolved_allergens` перечисляет их для предупреждения, а
`normalize_allergens` оставляет строку как есть, чтобы фильтр не принял её
за «ограничений нет».
"""
from __future__ import annotations

import re

# Разрешённые коды аллергенов — те же, что в `Ingredient.allergens` и
# `RecipeMetadata.allergens` (спека 02, раздел о схемах).
ALLERGEN_CODES: tuple[str, ...] = (
    "milk",
    "eggs",
    "fish",
    "tree_nuts",
    "peanut",
    "gluten",
    "wheat",
    "soy",
    "sesame",
    "mustard",
)

_LABELS: dict[str, str] = {
    "milk": "молоко",
    "eggs": "яйца",
    "fish": "рыба",
    "tree_nuts": "орехи",
    "peanut": "арахис",
    "gluten": "глютен",
    "wheat": "пшеница",
    "soy": "соя",
    "sesame": "кунжут",
    "mustard": "горчица",
}

_SYNONYMS: dict[str, str] = {
    **{code: code for code in ALLERGEN_CODES},
    # Молоко и лактоза
    "egg": "eggs",
    "молоко": "milk",
    "молочка": "milk",
    "молочный": "milk",
    "молочные": "milk",
    "молочные продукты": "milk",
    "молочное": "milk",
    "лактоза": "milk",
    "лактозу": "milk",
    "лактозная непереносимость": "milk",
    "непереносимость лактозы": "milk",
    "dairy": "milk",
    "milk protein": "milk",
    # Яйца
    "яйца": "eggs",
    "яйцо": "eggs",
    "яиц": "eggs",
    "яичный": "eggs",
    "яичные": "eggs",
    "яичная": "eggs",
    "яичный белок": "eggs",
    # Рыба и морепродукты
    "рыба": "fish",
    "рыбы": "fish",
    "рыбу": "fish",
    "рыбный": "fish",
    "рыбные": "fish",
    "рыбное": "fish",
    "морепродукты": "fish",
    "морепродуктов": "fish",
    "seafood": "fish",
    "fish": "fish",
    # Орехи (древесные) и семечки
    "tree nuts": "tree_nuts",
    "орехи": "tree_nuts",
    "орех": "tree_nuts",
    "орехов": "tree_nuts",
    "древесные орехи": "tree_nuts",
    "грецкие орехи": "tree_nuts",
    "грецкий орех": "tree_nuts",
    "миндаль": "tree_nuts",
    "миндаля": "tree_nuts",
    "фундук": "tree_nuts",
    "кешью": "tree_nuts",
    "фисташки": "tree_nuts",
    "фисташка": "tree_nuts",
    "кедровые орехи": "tree_nuts",
    "кедровый орех": "tree_nuts",
    "бразильский орех": "tree_nuts",
    "макадамия": "tree_nuts",
    "пекан": "tree_nuts",
    # Арахис
    "peanuts": "peanut",
    "арахис": "peanut",
    "арахиса": "peanut",
    "арахисовый": "peanut",
    "земляной орех": "peanut",
    # Глютен и пшеница
    "глютен": "gluten",
    "глютена": "gluten",
    "глютеновый": "gluten",
    "клейковина": "gluten",
    "пшеница": "wheat",
    "пшеницы": "wheat",
    "пшеничный": "wheat",
    "пшеничная": "wheat",
    "пшеничная мука": "wheat",
    # Соя
    "soya": "soy",
    "соя": "soy",
    "сои": "soy",
    "соевый": "soy",
    "соевые": "soy",
    "соевые продукты": "soy",
    # Кунжут
    "сезам": "sesame",
    "кунжут": "sesame",
    "кунжута": "sesame",
    "кунжутный": "sesame",
    "кунжутное семя": "sesame",
    # Горчица
    "горчица": "mustard",
    "горчицы": "mustard",
    "горчичный": "mustard",
}

_PREFIXES: tuple[str, ...] = (
    "аллергия на ",
    "аллергия на",
    "аллергия ",
    "непереносимость ",
    "не ест ",
    "без ",
)
_SPACES = re.compile(r"\s+")


def _clean(value: str) -> str:
    """Регистр, «ё», лишние пробелы и пунктуация по краям — без смысловых правок."""
    text = value.strip().casefold().replace("ё", "е")
    text = text.strip(" .,;:!?\"'«»")
    return _SPACES.sub(" ", text)


def _lookup(key: str) -> str | None:
    found = _SYNONYMS.get(key)
    if found is not None:
        return found
    for prefix in _PREFIXES:
        if key.startswith(prefix):
            rest = key[len(prefix):].strip()
            found = _SYNONYMS.get(rest)
            if found is not None:
                return found
    return None


def normalize_allergen(value: str) -> str | None:
    """Код аллергена для русского/английского названия или `None`, если неизвестно."""
    key = _clean(value)
    if not key:
        return None
    return _lookup(key)


def normalize_allergens(values: list[str]) -> list[str]:
    """Список кодов аллергенов; неизвестные значения сохраняются как есть.

    Порядок первого появления сохраняется, дубликаты убираются. Неизвестная
    строка не отбрасывается: так ограничение не превращается молча в «пусто».
    """
    result: list[str] = []
    for value in values:
        cleaned = _clean(value)
        if not cleaned:
            continue
        code = normalize_allergen(cleaned)
        item = code if code is not None else cleaned
        if item not in result:
            result.append(item)
    return result


def unresolved_allergens(values: list[str]) -> list[str]:
    """Значения, которые не удалось сопоставить ни с одним кодом аллергена."""
    result: list[str] = []
    for value in values:
        cleaned = _clean(value)
        if not cleaned or normalize_allergen(cleaned) is not None:
            continue
        if cleaned not in result:
            result.append(cleaned)
    return result


def allowed_allergen_codes() -> list[str]:
    """Коды аллергенов, которые понимает фильтр и подсказки интерфейса."""
    return list(ALLERGEN_CODES)


def label(code: str) -> str:
    """Русская подпись кода аллергена; неизвестный код возвращается как есть."""
    return _LABELS.get(code, code)
