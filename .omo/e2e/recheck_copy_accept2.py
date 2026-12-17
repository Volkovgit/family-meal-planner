"""Сделать консистентную копию accept2.db (с учётом WAL) в recheck-accepted.db."""
from __future__ import annotations

import sqlite3
from pathlib import Path

src_path = Path(".omo/e2e/accept2.db")
dst_path = Path(".omo/e2e/recheck-accepted.db")
if dst_path.exists():
    dst_path.unlink()
src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
dst = sqlite3.connect(dst_path)
with dst:
    src.backup(dst)
rows = dst.execute(
    "select id, state, is_active, week_request_id, request_version from plans "
    "where state='accepted' order by id").fetchall()
print("accepted plans:", rows)
print("week_requests:", dst.execute(
    "select id, week_key, version from week_requests order by id").fetchall())
src.close()
dst.close()
print("copied:", dst_path, dst_path.stat().st_size)
