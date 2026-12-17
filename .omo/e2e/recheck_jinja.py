"""Probe: почему пустые скобки в generate_result.html (Jinja2 globals/filters)."""
from __future__ import annotations

import jinja2

print("jinja2", jinja2.__version__)


def plural_ru(value: int, one: str, few: str, many: str) -> str:
    return f"{value}__{one}"


env = jinja2.Environment()
env.filters["plural_ru"] = plural_ru
env.globals.update(plural_ru=plural_ru)
env.globals["period"] = {"slot_count": 21}

srcs = {
    "direct": 'A=[{{ plural_ru(period.slot_count, "a", "b", "c") }}]',
    "filter": 'B=[{{ period.slot_count | plural_ru("a", "b", "c") }}]',
    "attr_float": 'C=[{{ plural_ru(21.0, "a", "b", "c") }}]',
    "str": 'D=[{{ plural_ru("21", "a", "b", "c") }}]',
}
for name, src in srcs.items():
    try:
        print(name, "->", env.from_string(src).render())
    except Exception as exc:  # noqa: BLE001
        print(name, "ERR", repr(exc)[:300])
# реальный вызов из приложения
from app.text import meals_count_genitive, days_word  # noqa: E402
print("app meals_count_genitive(21) =", meals_count_genitive(21))
print("app meals_count_genitive(93) =", meals_count_genitive(93))
print("app days_word(31) =", days_word(31))
