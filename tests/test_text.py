"""Русские склонения в текстах: «31 день», «из 93 приёмов» (E2E-02, E2E-19)."""
from __future__ import annotations

from decimal import Decimal

from app.text import (
    days_word,
    department_label,
    department_rank,
    meals_count_genitive,
    plural_ru,
    quantity,
    shop_quantity,
)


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


class _Spice:
    """Мини-продукт для `shop_quantity`: имя и проверенная плотность (или None)."""

    def __init__(self, name: str, density: str | None = None) -> None:
        self.name = name
        self.density_g_per_ml = Decimal(density) if density is not None else None


def test_shop_quantity_pcs_rounds_up_to_whole() -> None:
    """P1-02: «19,58 шт.» → «20 шт.», «0,66 шт.» → «1 шт.», без дробных штук."""
    assert shop_quantity(Decimal("19.58"), "pcs") == "20\u00a0шт."
    assert shop_quantity(Decimal("0.66"), "pcs") == "1\u00a0шт."
    assert shop_quantity(Decimal("10"), "pcs") == "10\u00a0шт."
    assert shop_quantity(None, "pcs") == "—"


def test_shop_quantity_grams_and_ml_are_rounded_up() -> None:
    """P1-02: граммы/мл округляются вверх до разумной градации, а не «361,12 мл»."""
    assert shop_quantity(Decimal("361.12"), "ml") == "365\u00a0мл"
    assert shop_quantity(Decimal("1055.25"), "ml") == "1\u00a0060\u00a0мл"
    assert shop_quantity(Decimal("2625"), "g") == "2\u00a0625\u00a0г"
    assert shop_quantity(Decimal("42.3"), "g") == "43\u00a0г"
    assert shop_quantity(Decimal("0"), "g") == "0\u00a0г"


def test_shop_quantity_small_spices_become_teaspoon_or_pack() -> None:
    """P1-02: «6,33 мл кумина» → «≈ 1 ч. л.» при плотности, иначе «≈ 1 упаковка»."""
    with_density = shop_quantity(Decimal("6.33"), "ml", _Spice("Кумин молотый", "0.5"))
    assert with_density == "≈ 2\u00a0ч.\u00a0л."
    no_density = shop_quantity(Decimal("6.33"), "ml", _Spice("Кумин молотый"))
    assert no_density == "≈ 1 упаковка"
    pinch = shop_quantity(Decimal("0.4"), "g", _Spice("Соль"))
    assert pinch == "≈ 1 упаковка"
    # Обычный продукт без плотности меньше 10 г округляется до целого, а не «упаковка».
    assert shop_quantity(Decimal("6.4"), "g", _Spice("Сыр")) == "7\u00a0г"


def test_shop_quantity_does_not_change_recipe_quantity() -> None:
    """Новый хелпер не ломает `quantity()` для рецептов/PDF (E2E-11)."""
    assert quantity(Decimal("8.9"), "pcs") == "8,9\u00a0шт."
    assert quantity(Decimal("1360.77711"), "g") == "1360,78\u00a0г"


def test_department_label_is_human_readable_and_ordered() -> None:
    """P1-02: заголовки отделов для витрины, единый порядок, неизвестные — в конец."""
    assert department_label("бакалея", shop=True) == "Крупы и бакалея"
    assert department_label("молочные-яйца", shop=True) == "Молочные продукты и яйца"
    assert department_label("мясо-рыба", shop=True) == "Мясо и рыба"
    assert department_label("овощи-фрукты", shop=True) == "Овощи и фрукты"
    assert department_label("продукты", shop=True) == "Прочее"
    assert department_label("рыба", shop=True) == "Рыба"
    # PDF-подписи не изменились.
    assert department_label("бакалея") == "Бакалея"
    assert department_label("молочка") == "Молочные продукты"
    assert department_label("") == "Прочее"
    assert department_label("неведомый отдел") == "Неведомый отдел"
    assert department_rank("бакалея") < department_rank("прочее") < department_rank("zzz")
