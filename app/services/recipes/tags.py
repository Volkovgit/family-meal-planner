"""Теги рецепта: приём пищи и способ приготовления (спека 2026-12-07-simple-menu-flow).

Пользователь вводит теги свободным текстом, поэтому нормализация прощает регистр,
лишние пробелы и «ё»/«е»: «Жарка», « жарка » и «жарить» дают один и тот же тег.
Неизвестные теги сохраняются как есть — каталог не теряет пользовательские пометки.
"""
from __future__ import annotations

KNOWN_TAGS: tuple[str, ...] = (
    "завтрак", "обед", "ужин", "перекус", "жарка", "тушёные", "запечённые", "варка", "на пару",
    "салат", "суп", "выпечка", "быстрое",
)

# Синонимы записываются уже в нормализованном виде (casefold, «ё» → «е»).
_SYNONYMS: dict[str, str] = {
    "жарить": "жарка",
    "обжаривание": "жарка",
    "обжарить": "жарка",
    "запеченное": "запечённые",
    "запеченная": "запечённые",
    "запекание": "запечённые",
    "запечь": "запечённые",
    "тушеные": "тушёные",
    "тушеное": "тушёные",
    "тушение": "тушёные",
    "тушить": "тушёные",
    "варить": "варка",
    "отварное": "варка",
    "пароварка": "на пару",
    "быстро": "быстрое",
    "выпекать": "выпечка",
}


def _key(value: str) -> str:
    """Нормализованный ключ тега: без пробелов по краям, нижний регистр, «ё» → «е»."""
    return " ".join(value.strip().casefold().replace("ё", "е").split())


_KNOWN_BY_KEY: dict[str, str] = {_key(tag): tag for tag in KNOWN_TAGS}


def normalize_tag(value: str) -> str:
    """Канонический тег из `KNOWN_TAGS` либо очищенная строка для неизвестного тега."""
    key = _key(value)
    if not key:
        return ""
    return _SYNONYMS.get(key) or _KNOWN_BY_KEY.get(key) or key


def normalize_tags(values: list[str] | str) -> list[str]:
    """Теги через запятую: нормализация, без пустых, уникальные в порядке ввода."""
    parts = values.split(",") if isinstance(values, str) else values
    result: list[str] = []
    for part in parts:
        tag = normalize_tag(part)
        if tag and tag not in result:
            result.append(tag)
    return result


def tag_label(tag: str) -> str:
    """Человекочитаемая подпись: известные теги с заглавной буквы, остальные как есть."""
    if tag in KNOWN_TAGS:
        return tag[0].upper() + tag[1:]
    return tag
