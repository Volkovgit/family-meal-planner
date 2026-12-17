from __future__ import annotations

import re
from pathlib import Path

lines = Path(".omo/e2e/logs2/mp.log").read_text(encoding="utf-8", errors="replace").splitlines()
patterns = ("status=", "Галочка", "галочк", "устаревшая ревизия", "нельзя утвердить",
            "конфликт версий", "не найден", "not enough", "Invalid week")
for i, line in enumerate(lines, start=1):
    if any(p in line for p in patterns):
        print(f"{i}: {line}")
