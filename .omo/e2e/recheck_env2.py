"""Probe: что именно возвращает зарегистрированный в Jinja plural_ru."""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import app.web.routes.pages as pages  # noqa: E402

func = pages.templates.env.globals["plural_ru"]
print("module attr id:", id(pages.plural_ru), "env id:", id(func), "same:", func is pages.plural_ru)
print("source:\n", inspect.getsource(func))
print("direct call:", repr(func(21, "приёма", "приёмов", "приёмов")))
print("filtr call:", repr(pages.templates.env.filters["plural_ru"](21, "приёма", "приёмов", "приёмов")))
print("module attr call:", repr(pages.plural_ru(21, "приёма", "приёмов", "приёмов")))
print("quote:", pages.templates.env.from_string("{{ plural_ru(21, 'a', 'b', 'c') }}").render())
print("quote named:", pages.templates.env.from_string(
    "{{ plural_ru(value=21, one='a', few='b', many='c') }}").render())
