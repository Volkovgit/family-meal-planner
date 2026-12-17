from __future__ import annotations

from pathlib import Path

for name in (".omo/e2e/logs/mp.log", ".omo/e2e/logs2/mp.log"):
    print("=====", name)
    lines = Path(name).read_text(encoding="utf-8", errors="replace").splitlines()
    patterns = ("web generate", "status=", "no_solution", "timed_out", "конфликт версий",
                "устаревшая ревизия", "непригоден", "порция", "нельзя утвердить",
                "not enough", "Invalid week", "Галочка")
    for i, line in enumerate(lines, start=1):
        if any(p in line for p in patterns):
            print(f"{i}: {line}")
