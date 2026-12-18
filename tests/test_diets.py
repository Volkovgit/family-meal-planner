"""Нормализация диеты и разбор «диеты по дням» (P1-05)."""
from __future__ import annotations

from app.services.diets import (
    DIET_BY_DAY_MESSAGE,
    DIET_CODES,
    DIET_UNRESOLVED_MESSAGE,
    DietSpec,
    allowed_diet_codes,
    diet_label,
    diet_matches,
    is_diet_by_day,
    normalize_diet,
    parse_diet,
)


def test_known_russian_and_english_diets_normalize_to_codes() -> None:
    assert normalize_diet("вегетарианская") == "vegetarian"
    assert normalize_diet("Вегетарианское") == "vegetarian"
    assert normalize_diet("vegetarian") == "vegetarian"
    assert normalize_diet("веганская") == "vegan"
    assert normalize_diet("веган") == "vegan"
    assert normalize_diet("без глютена") == "gluten_free"
    assert normalize_diet("безглютеновая") == "gluten_free"
    assert normalize_diet("gluten free") == "gluten_free"
    assert normalize_diet("без молочного") == "dairy_free"
    assert normalize_diet("без молока") == "dairy_free"
    assert normalize_diet("без лактозы") == "dairy_free"
    assert normalize_diet("Диета: вегетарианская") == "vegetarian"
    assert normalize_diet("  вегетарианская  ") == "vegetarian"
    assert normalize_diet("") is None
    assert normalize_diet(None) is None
    assert normalize_diet("нечто непонятное") is None


def test_allowed_diet_codes_match_contract_diet_tags() -> None:
    assert allowed_diet_codes() == list(DIET_CODES)
    assert set(DIET_CODES) == {"vegetarian", "vegan", "gluten_free", "dairy_free"}
    assert diet_label("vegetarian") == "вегетарианская"
    assert diet_label("unknown") == "unknown"


def test_diet_by_day_is_detected_and_refused_honestly() -> None:
    for value in (
        "вегетарианская по пятницам",
        "веганская по понедельникам",
        "по дням",
        "без молочного по выходным",
        "по будням",
        "каждый вторник вегетарианская",
    ):
        assert is_diet_by_day(value), value
        spec = parse_diet(value)
        assert spec.by_day is True, value
        assert spec.active is False
        assert spec.value is None
        assert spec.warning() == DIET_BY_DAY_MESSAGE
    assert is_diet_by_day("вегетарианская") is False
    assert is_diet_by_day(None) is False
    assert DIET_BY_DAY_MESSAGE.startswith("Диета по дням не поддерживается")
    assert "исключите продукты" in DIET_BY_DAY_MESSAGE


def test_unknown_diet_keeps_value_and_gives_hint() -> None:
    spec = parse_diet("кетогенная")
    assert spec.unresolved is True
    assert spec.code is None
    assert spec.value == "кетогенная"
    assert spec.active is True
    assert spec.warning() == DIET_UNRESOLVED_MESSAGE.format(value="кетогенная")


def test_empty_diet_is_inactive_without_warning() -> None:
    for value in (None, "", "   "):
        spec = parse_diet(value)
        assert spec == DietSpec(code=None, value=None, label=None)
        assert spec.active is False
        assert spec.warning() is None


def test_diet_matches_respects_nesting_and_exact_unknown_tag() -> None:
    # Вегетарианская диета требует тег vegetarian или vegan.
    assert diet_matches(["vegetarian"], "вегетарианская")
    assert diet_matches(["vegan"], "вегетарианская")
    assert not diet_matches(["gluten_free"], "вегетарианская")
    # Веганская диета не принимает просто вегетарианский тег.
    assert diet_matches(["vegan"], "веганская")
    assert not diet_matches(["vegetarian"], "веганская")
    # Без молочного: dairy_free или vegan.
    assert diet_matches(["dairy_free"], "без молочного")
    assert diet_matches(["vegan"], "без молочного")
    assert not diet_matches(["vegetarian"], "без молочного")
    # Без глютена — только точный тег.
    assert diet_matches(["gluten_free"], "без глютена")
    assert not diet_matches(["vegetarian"], "без глютена")
    # Неизвестная строка — как раньше: точное вхождение в теги.
    assert diet_matches(["кетогенная"], "кетогенная")
    assert not diet_matches(["vegetarian"], "кетогенная")
    # Пустая диета и диета по дням фильтр не применяют.
    assert diet_matches([], None)
    assert diet_matches([], "вегетарианская по пятницам")
