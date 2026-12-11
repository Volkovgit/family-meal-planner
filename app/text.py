"""Русские текстовые формы: склонения числительных (07 § тексты, E2E-19).

Один источник истины для веба, CLI и PDF: `plural_ru(31, 'день', 'дня', 'дней')`.
Живёт отдельным модулем без зависимостей от сервисов, чтобы планировщик и
рендерер отчётов не тянули веб-слой.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

_UNITS = {
    "g": ("г", "г", "г"),
    "ml": ("мл", "мл", "мл"),
    "pcs": ("шт.", "шт.", "шт."),
}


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


def quantity(value: Decimal | None, unit: str) -> str:
    """Количество с единицей и без «хвостов» Decimal: «1,5 кг», «400 г», «2 шт.» (E2E-11)."""
    if value is None:
        return "—"
    amount = Decimal(value)
    if amount == amount.to_integral_value():
        number = f"{int(amount):,}".replace(",", "\u00a0")
    else:
        trimmed = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).normalize()
        number = f"{trimmed:f}".replace(".", ",")
    return f"{number}\u00a0{_unit_plural(unit, amount)}"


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
