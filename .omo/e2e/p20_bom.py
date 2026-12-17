"""Кейс 4b: BOM в config.toml — что видит пользователь (CLI, до браузера)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

target = Path(".omo/e2e/config-bom.toml")
target.write_bytes(b"\xef\xbb\xbf" + Path(".omo/e2e/config-run2.toml").read_bytes())
print("создан:", target, target.stat().st_size, "байт")

env_cmd = ["uv", "run", "mp", "doctor"]
result = subprocess.run(
    env_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
    env={**__import__("os").environ, "MP_CONFIG": str(target), "PYTHONIOENCODING": "utf-8"},
    shell=True,
)
print("код возврата:", result.returncode)
print("stdout:", result.stdout[-3000:])
print("stderr:", result.stderr[-4000:])
