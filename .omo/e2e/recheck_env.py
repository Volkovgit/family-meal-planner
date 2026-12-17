"""Probe: воспроизвести рендер generate_result.html вне сервера и найти причину пустых скобок."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from jinja2 import Undefined  # noqa: E402

from app.web.routes.pages import templates  # noqa: E402

env = templates.env
print("global plural_ru:", env.globals.get("plural_ru"))
print("filter plural_ru:", env.filters.get("plural_ru"))
snippet = "X=[{{ plural_ru(21, 'приёма', 'приёмов', 'приёмов') }}] Y=[{{ 21 | plural_ru('приёма', 'приёмов', 'приёмов') }}]"
print(env.from_string(snippet).render())
tpl = env.get_template("generate_result.html")
print("get_template ->", type(tpl))
