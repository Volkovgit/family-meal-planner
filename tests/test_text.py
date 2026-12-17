"""Русские склонения в текстах: «31 день», «из 93 приёмов» (E2E-02, E2E-19)."""
from __future__ import annotations

from decimal import Decimal

from app.text import days_word, meals_count_genitive, plural_ru, quantity


def test_days_word_singular_and_plural() -> None:
    """E2E-19: «31 день», а не «31 дней»; «7 дней» и «21 день»."""
    assert days_word(31) == "31 день"
    assert days_word(7) == "7 дней"
    assert days_word(21) == "21 день"
    assert days_word(1) == "1 день"


def test_meals_count_genitive_for_any_n() -> None:
    """Родительный падеж множественного числа при «из N»: «из 93 приёмов»."""
    assert meals_count_genitive(93) == "93 приёмов"
    assert meals_count_genitive(21) == "21 приёма"
    assert meals_count_genitive(1) == "1 приёма"
    assert meals_count_genitive(11) == "11 приёмов"
    assert meals_count_genitive(22) == "22 приёмов"


def test_plural_ru_boundaries() -> None:
    """11–14 — всегда many, x1 — one, 2–4 — few."""
    assert plural_ru(1, "день", "дня", "дней") == "день"
    assert plural_ru(3, "день", "дня", "дней") == "дня"
    assert plural_ru(7, "день", "дня", "дней") == "дней"
    assert plural_ru(11, "день", "дня", "дней") == "дней"
    assert plural_ru(21, "день", "дня", "дней") == "день"


def test_quantity_trims_decimal_tail_and_translates_units() -> None:
    """E2E-11: «8,7 шт.», «1 360,78 г», без хвостов Decimal и латинских кодов."""
    assert quantity(Decimal("8.7000000000000000000000000"), "pcs") == "8,7\u00a0шт."
    assert quantity(Decimal("1360.77711"), "g") == "1360,78\u00a0г"
    assert quantity(Decimal("1920"), "ml") == "1\u00a0920\u00a0мл"
    assert quantity(Decimal("1"), "pcs") == "1\u00a0шт."
    assert quantity(None, "g") == "—"
    assert quantity(Decimal("2.5"), "pack") == "2,5\u00a0pack"
