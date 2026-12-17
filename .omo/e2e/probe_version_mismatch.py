from __future__ import annotations

import re
import sqlite3
import urllib.request

html = urllib.request.urlopen("http://127.0.0.1:8012/plan?week=2027-W03").read().decode("utf-8")
match = re.search(r'name="version" value="(\d+)"', html)
print("version в форме /plan?week=2027-W03:", match.group(1) if match else "нет")
conn = sqlite3.connect("file:.omo/e2e/run2.db?mode=ro", uri=True)
print("версия анкеты в БД:", conn.execute(
    "select version from week_requests where week_key='2027-W03'").fetchone())
print("request_version активного плана:", conn.execute(
    "select p.request_version, p.revision from plans p join week_requests w on w.id=p.week_request_id "
    "where w.week_key='2027-W03' and p.is_active=1").fetchone())
print("\nвсе версии 2027-W03:", conn.execute(
    "select version from week_requests where week_key='2027-W03'").fetchall())
print("история планов:", conn.execute(
    "select p.id, p.revision, p.state, p.request_version from plans p join week_requests w "
    "on w.id=p.week_request_id where w.week_key='2027-W03' order by p.revision").fetchall())
