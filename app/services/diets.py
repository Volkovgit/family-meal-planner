"""Нормализация диеты к тегам каталога (P1-05).

`MenuRequest.diet` — произвольная строка: пользователь пишет «вегетарианская»,
«без глютена» или «вегетарианская по пятницам». Фильтр и проверка меню
сравнивают её с `RecipeMetadata.diet_tags` (`vegetarian`, `vegan`,
`gluten_free`, …), поэтому здесь — единый словарь синонимов и честный разбор.

Диета по дням («по пятницам», «по вторникам») контрактом `MenuRequest` не
поддерживается (нет поля дней) — модуль не угадывает и не блокирует молча весь
каталог, а возвращает `DietSpec` с `by_day=True` и понятным сообщением
`DIET_BY_DAY_MESSAGE`. Неизвестная строка тоже не превращается в «пусто»:
`code=None`, `unresolved=True`, строка сохраняется как тег и подсказка
говорит, какие диеты понимает фильтр.

Совместимость тегов: «веганская» подразумевает «вегетарианскую» (веган —
частный случай вегетарианства), поэтому рецепт с `vegetarian` подходит под
запрос `vegan`; обратное неверно. Для остальных тегов — точное совпадение.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

# Разрешённые коды диет — те же, что в `RecipeMetadata.diet_tags` (спека 02).
DIET_CODES: tuple[str, ...] = (
    "vegetarian",
    "vegan",
    "gluten_free",
    "dairy_free",
)

_LABELS: dict[str, str] = {
    "vegetarian": "вегетарианская",
    "vegan": "веганская",
    "gluten_free": "без глютена",
    "dairy_free": "без молочного",
}

# Теги, которые считаются выполненными при наличии указанного тега у рецепта:
# рецепт вегана подходит вегетарианцу, но не наоборот.
_IMPLIED_BY: dict[str, tuple[str, ...]] = {
    "vegan": ("vegan",),
    "vegetarian": ("vegetarian", "vegan"),
    "gluten_free": ("gluten_free",),
    "dairy_free": ("dairy_free", "vegan"),
}

_SYNONYMS: dict[str, str] = {
    **{code: code for code in DIET_CODES},
    # Вегетарианская
    "вегетарианская": "vegetarian",
    "вегетарианское": "vegetarian",
    "вегетарианский": "vegetarian",
    "вегетарианец": "vegetarian",
    "вегетарианство": "vegetarian",
    "вегетарианская диета": "vegetarian",
    "vegetarian": "vegetarian",
    "ово-лакто": "vegetarian",
    "ово-лакто-вегетарианская": "vegetarian",
    # Веганская
    "веганская": "vegan",
    "веганское": "vegan",
    "веган": "vegan",
    "веганка": "vegan",
    "веганство": "vegan",
    "веганская диета": "vegan",
    "vegan": "vegan",
    "строгая вегетарианская": "vegan",
    # Без глютена
    "без глютена": "gluten_free",
    "безглютеновая": "gluten_free",
    "безглютеновое": "gluten_free",
    "безглютеновый": "gluten_free",
    "не содержит глютена": "gluten_free",
    "без клейковины": "gluten_free",
    "gluten free": "gluten_free",
    "gluten-free": "gluten_free",
    "gluten_free": "gluten_free",
    # Без молочного
    "без молочного": "dairy_free",
    "без молочки": "dairy_free",
    "без молока": "dairy_free",
    "без лактозы": "dairy_free",
    "безлактозная": "dairy_free",
    "безлактозное": "dairy_free",
    "безлактозный": "dairy_free",
    "непереносимость лактозы": "dairy_free",
    "lactose free": "dairy_free",
    "lactose-free": "dairy_free",
    "dairy free": "dairy_free",
    "dairy-free": "dairy_free",
    "dairy_free": "dairy_free",
}

# Слова, означающие «диета по дням/датам»: контракт не хранит дни диеты.
_BY_DAY = re.compile(
    r"\b(?:по|в)\s+(?:пн|вт|ср|чт|пт|сб|вс|понедельник\w*|вторник\w*|сред\w*|четверг\w*|"
    r"пятниц\w*|суббот\w*|воскресень\w*|выходн\w*|будн\w*|дням|дням недели|дням)\b"
    r"|\b(?:каждый|каждую|каждое|каждые)\s+"
    r"(?:понедельник|вторник|сред\w*|четверг|пятниц\w*|суббот\w*|воскресень\w*)\b"
    r"|\bпо\s+дням\b|\bпо\s+выходным\b|\bпо\s+будням\b",
    re.IGNORECASE,
)
_PREFIXES: tuple[str, ...] = (
    "диета ",
    "диета: ",
    "диета - ",
    "тип питания: ",
    "питание: ",
)
_SPACES = re.compile(r"\s+")

DIET_BY_DAY_MESSAGE = (
    "Диета по дням не поддерживается: выберите общую диету или исключите продукты. "
    "Например, вместо «вегетарианская по пятницам» выберите «вегетарианская» и "
    "добавьте продукты, которые нельзя есть в остальные дни, в исключения."
)
DIET_UNRESOLVED_MESSAGE = (
    "Диета «{value}» не распознана и не будет применена: фильтр понимает только "
    "вегетарианскую, веганскую, без глютена и без молочного. Выберите одну из них "
    "или исключите продукты."
)


@dataclass(frozen=True)
class DietSpec:
    """Разобранная диета запроса.

    `code` — нормализованный тег (`vegetarian`, `vegan`, `gluten_free`,
    `dairy_free`) или `None`; `value` — строка, которую сравнивает фильтр
    (код для известной диеты, исходная строка для неизвестной — чтобы не
    превратить ограничение молча в «пусто»); `by_day` — диета по дням/дням
    недели (не поддерживается контрактом); `unresolved` — неизвестная строка.
    """

    code: str | None
    value: str | None
    label: str | None
    by_day: bool = False
    unresolved: bool = False
    known_codes: tuple[str, ...] = DIET_CODES

    @property
    def active(self) -> bool:
        """True, если диета должна применяться фильтром (есть тег для сравнения)."""
        return self.value is not None and not self.by_day

    def warning(self) -> str | None:
        """Понятное предупреждение для пользователя или `None` для известной диеты."""
        if self.by_day:
            return DIET_BY_DAY_MESSAGE
        if self.unresolved and self.value is not None:
            return DIET_UNRESOLVED_MESSAGE.format(value=self.value)
        return None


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


def normalize_diet(value: str | None) -> str | None:
    """Код диеты для русского/английского названия или `None`, если неизвестно."""
    if value is None:
        return None
    key = _clean(value)
    if not key:
        return None
    return _lookup(key)


def is_diet_by_day(value: str | None) -> bool:
    """True, если строка задаёт диету по дням недели («по пятницам», «по будням»)."""
    if value is None:
        return False
    return bool(_BY_DAY.search(_clean(value)))


def parse_diet(value: str | None) -> DietSpec:
    """Разобрать `MenuRequest.diet` в `DietSpec` без угадывания.

    Пустая строка — `DietSpec(None, None, None)` (диеты нет). Диета по дням —
    `by_day=True`, `value=None`: фильтр не блокирует каталог молча. Неизвестная
    строка — `unresolved=True`, `value` = очищенная строка (фильтр её применит
    как точный тег, а UI покажет подсказку).
    """
    if value is None:
        return DietSpec(code=None, value=None, label=None)
    cleaned = _clean(value)
    if not cleaned:
        return DietSpec(code=None, value=None, label=None)
    if is_diet_by_day(cleaned):
        return DietSpec(code=None, value=None, label=None, by_day=True)
    code = _lookup(cleaned)
    if code is not None:
        return DietSpec(code=code, value=code, label=_LABELS.get(code, code))
    return DietSpec(code=None, value=cleaned, label=None, unresolved=True)


def diet_label(code: str) -> str:
    """Русская подпись тега диеты; неизвестный тег возвращается как есть."""
    return _LABELS.get(code, code)


def allowed_diet_codes() -> list[str]:
    """Коды диет, которые понимает фильтр и подсказки интерфейса."""
    return list(DIET_CODES)


def diet_matches(recipe_tags: Iterable[str], diet: str | None) -> bool:
    """Совместим ли рецепт с диетой запроса.

    Для известных кодов — с учётом вложенности (`vegan` ⇒ `vegetarian`,
    `vegan` ⇒ `dairy_free`); для неизвестной строки — точное вхождение в теги,
    как раньше (ограничение не теряется). Пустая диета подходит всем.
    """
    spec = parse_diet(diet)
    if spec.value is None:
        return True
    tags = set(recipe_tags)
    if spec.code is not None:
        return bool(tags & set(_IMPLIED_BY.get(spec.code, (spec.code,))))
    return spec.value in tags
