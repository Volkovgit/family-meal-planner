from __future__ import annotations

import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
from app.services.contracts import MenuPeriod  # noqa: E402

now = datetime.now(ZoneInfo("Europe/Moscow"))
iso = now.isocalendar()
print("now", now.isoformat(), "key", f"{iso.year}-W{iso.week:02d}")
for key in ["2026-W50", "2027-W02", "2027-W05", "2026-01-05-P8", "2026-W99", "плохой-ключ"]:
    try:
        period = MenuPeriod.from_key(key)
        print(key, "->", period.start_date, period.end_date, period.duration_days)
    except ValueError as exc:
        print(key, "-> ValueError:", exc)
