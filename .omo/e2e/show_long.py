from __future__ import annotations

import json

data = json.load(open(".omo/e2e/long-period-precise.json", encoding="utf-8"))
for r in data:
    print(r["tag"], "elapsed:", r["elapsed_s"], "| status:", r["status"], "| accept:", r["accept"])
    print("  reasons:", r["reasons"][:2])
    print("  лог:")
    for ln in r["log"]:
        if any(k in ln for k in ("search", "timed", "web generate", "validate", "План")):
            print("   ", ln)
    print()
