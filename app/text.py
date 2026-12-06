"""Русские текстовые формы: склонения числительных (07 § тексты, E2E-19).

Один источник истины для веба, CLI и PDF: `plural_ru(31, 'день', 'дня', 'дней')`.
Живёт отдельным модулем без зависимостей от сервисов, чтобы планировщик и
рендерер отчётов не тянули веб-слой.
"""
from __future__ import annotations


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
