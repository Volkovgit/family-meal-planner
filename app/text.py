"""Русские текстовые формы: склонения числительных и подписи списка покупок (07 § тексты, E2E-19).

Один источник истины для веба, CLI и PDF: `plural_ru(31, 'день', 'дня', 'дней')`.
Живёт отдельным модулем без зависимостей от сервисов, чтобы планировщик и
рендерер отчётов не тянули веб-слой.
"""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Protocol

_UNITS = {
    "g": ("г", "г", "г"),
    "ml": ("мл", "мл", "мл"),
    "pcs": ("шт.", "шт.", "шт."),
}


class ShopIngredient(Protocol):
    """Минимум полей продукта, нужный `shop_quantity` (без импорта контрактов)."""

    name: str
    density_g_per_ml: Decimal | None


def _unit_plural(unit: str, count: Decimal) -> str:
    forms = _UNITS.get(unit, (unit, unit, unit))
    if count % 1 != 0:
        return forms[2]
    remainder_100 = int(count) % 100
    if 11 <= remainder_100 <= 14:
        return forms[2]
    remainder_10 = int(count) % 10
    if remainder_10 == 1:
        return forms[0]
    if 2 <= remainder_10 <= 4:
        return forms[1]
    return forms[2]


def _format_number(amount: Decimal) -> str:
    """Число по-русски: целое с неразрывным разделителем тысяч, дробное — с запятой."""
    if amount == amount.to_integral_value():
        return f"{int(amount):,}".replace(",", "\u00a0")
    trimmed = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).normalize()
    return f"{trimmed:f}".replace(".", ",")


def quantity(value: Decimal | None, unit: str) -> str:
    """Количество с единицей и без «хвостов» Decimal: «1,5 кг», «400 г», «2 шт.» (E2E-11)."""
    if value is None:
        return "—"
    amount = Decimal(value)
    return f"{_format_number(amount)}\u00a0{_unit_plural(unit, amount)}"


# Градация округления для списка покупок: покупать «6,33 мл» специи бессмысленно.
# (порог, шаг) — применяется округление вверх: от 100 г/мл шаг 5 (2 625 г → 2 625 г,
# 361,12 г → 365 г), меньше 100 — до 1 г/мл.
_SHOP_GRID: tuple[tuple[int, int], ...] = ((100, 5), (0, 1))
# Малые добавки без плотности: «1 упаковка» понятнее, чем «0,4 г».
_SPICE_HINTS = (
    "кумин", "зира", "кориандр", "паприка", "куркума", "корица", "перец", "специ",
    "соль", "сода", "разрыхлитель", "ванилин", "горчиц", "хмели", "орех",
)
# Объём одной чайной ложки в мл — только для жидкостей с проверенной плотностью.
_TEASPOON_ML = Decimal(5)


def _round_up_to(value: Decimal, step: int) -> Decimal:
    step_dec = Decimal(step)
    return (value / step_dec).to_integral_value(rounding=ROUND_CEILING) * step_dec


def _shop_step(amount: Decimal) -> int:
    for threshold, step in _SHOP_GRID:
        if amount >= threshold:
            return step
    return 1


def shop_quantity(
    value: Decimal | None, unit: str, ingredient: ShopIngredient | None = None,
) -> str:
    """Количество для списка покупок: целые штуки и округлённые граммы/миллилитры (P1-02).

    - `pcs` — всегда вверх до целого: «19,58 шт.» → «20 шт.».
    - `g`/`ml` — вверх до градации: ≥1000 → шаг 10, ≥100 → шаг 5, иначе 1 г/мл.
    - меньше 10 мл с проверенной плотностью — «≈ 1 ч. л.» (≈5 мл, округление вверх).
    - меньше 10 г/мл специй/добавок без плотности или меньше 1 — «≈ 1 упаковка».

    `ingredient` — объект `Ingredient` (нужны `name` и `density_g_per_ml`): без
    проверенной плотности объём в ложки не переводим, не догадываемся.
    """
    if value is None:
        return "—"
    amount = Decimal(value)
    if amount <= 0:
        return quantity(amount, unit)
    if unit == "pcs":
        whole = amount.to_integral_value(rounding=ROUND_CEILING)
        return f"{_format_number(whole)}\u00a0{_unit_plural('pcs', whole)}"
    if unit in ("g", "ml"):
        if amount < 10:
            density = ingredient.density_g_per_ml if ingredient is not None else None
            name = ingredient.name.casefold() if ingredient is not None else ""
            if unit == "ml" and density is not None and density > 0:
                spoons = max(
                    (amount / _TEASPOON_ML).to_integral_value(rounding=ROUND_CEILING),
                    Decimal(1),
                )
                return f"≈ {_format_number(spoons)}\u00a0ч.\u00a0л."
            if amount < 1 or any(hint in name for hint in _SPICE_HINTS):
                return "≈ 1 упаковка"
        rounded = _round_up_to(amount, _shop_step(amount))
        return quantity(rounded, unit)
    return quantity(amount, unit)


def plural_ru(value: int, one: str, few: str, many: str) -> str:
    """Русское склонение: plural_ru(31, 'день', 'дня', 'дней')."""
    remainder_100 = abs(value) % 100
    remainder_10 = abs(value) % 10
    if 11 <= remainder_100 <= 14:
        return many
    if remainder_10 == 1:
        return one
    if 2 <= remainder_10 <= 4:
        return few
    return many


def days_word(value: int) -> str:
    """«7 дней», «31 день» (E2E-19)."""
    return f"{value} {plural_ru(value, 'день', 'дня', 'дней')}"


def meals_count_genitive(value: int) -> str:
    """Родительный падеж множественного числа для «из N …»: «из 93 приёмов», «из 21 приёма»."""
    word = plural_ru(value, "приёма", "приёмов", "приёмов")
    return f"{value} {word}"


def products_word(value: int) -> str:
    """«1 продукт», «3 продукта», «5 продуктов» для итоговой строки списка покупок."""
    return f"{value} {plural_ru(value, 'продукт', 'продукта', 'продуктов')}"


# Отделы каталога: человекочитаемые заголовки и единый порядок (P1-02).
# Подписи совпадают с PDF (`report.renderer._department_label`), чтобы витрина и PDF
# не расходились; для витрины `department_label(..., shop=True)` добавляет уточнения.
DEPARTMENT_ORDER: tuple[str, ...] = (
    "хлеб-выпечка",
    "овощи-фрукты",
    "мясо-рыба",
    "мясо-птица",
    "рыба",
    "молочка",
    "молочные-яйца",
    "бакалея",
    "заморозка",
    "прочее",
)
_DEPARTMENT_NAMES: dict[str, str] = {
    "хлеб-выпечка": "Хлеб и выпечка",
    "овощи-фрукты": "Овощи и фрукты",
    "мясо-рыба": "Мясо и рыба",
    "мясо-птица": "Мясо и птица",
    "рыба": "Рыба",
    "молочка": "Молочные продукты",
    "молочные-яйца": "Молочные продукты и яйца",
    "бакалея": "Бакалея",
    "заморозка": "Заморозка",
    "продукты": "Прочее",
    "прочее": "Прочее",
}
# Уточняющие заголовки именно для витрины списка покупок (P1-02).
_SHOP_DEPARTMENT_NAMES: dict[str, str] = {
    "бакалея": "Крупы и бакалея",
    "молочка": "Молочные продукты и яйца",
    "молочные-яйца": "Молочные продукты и яйца",
    "мясо-рыба": "Мясо и рыба",
    "овощи-фрукты": "Овощи и фрукты",
    "продукты": "Прочее",
    "рыба": "Рыба",
}


def department_label(department: str, *, shop: bool = False) -> str:
    """Заголовок отдела: «Бакалея» (PDF) / «Крупы и бакалея» (витрина, `shop=True`) (P1-02)."""
    cleaned = department.strip() or "прочее"
    key = cleaned.casefold()
    if shop and key in _SHOP_DEPARTMENT_NAMES:
        return _SHOP_DEPARTMENT_NAMES[key]
    return _DEPARTMENT_NAMES.get(key, cleaned[:1].upper() + cleaned[1:])


def department_rank(department: str) -> int:
    """Позиция отдела в едином порядке списка покупок; неизвестные — в конец."""
    cleaned = department.strip().casefold() or "прочее"
    try:
        return DEPARTMENT_ORDER.index(cleaned)
    except ValueError:
        return len(DEPARTMENT_ORDER)
