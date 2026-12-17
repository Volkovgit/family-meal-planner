from __future__ import annotations

from pathlib import Path

targets = {
    ".omo/e2e/logs2/mp.log": ("ingredient added id=207", "recipe added id=62",
                              "порция m1=1.75 вне portion_rules", "Галочка",
                              "статус", "timed_out draft=16", "timed_out draft=17",
                              "2036-06-01-P31 status=ready", "2035-W06: ожидалась"),
    ".omo/e2e/logs/mp.log": ("no_solution_found", "timed_out draft=1", "needs_data draft=2",
                             "needs_data draft=3"),
}
for name, needles in targets.items():
    print("=====", name)
    lines = Path(name).read_text(encoding="utf-8", errors="replace").splitlines()
    for i, line in enumerate(lines, start=1):
        for needle in needles:
            if needle in line:
                print(f"{i}: {line}")
                break
