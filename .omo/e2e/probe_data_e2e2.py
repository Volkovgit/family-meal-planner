from __future__ import annotations

import json
import sqlite3

conn = sqlite3.connect("file:data/e2e.db?mode=ro", uri=True)
print("recipes:", conn.execute("select count(*) from recipes").fetchone())
print("\nplans:")
for row in conn.execute("select id, week_request_id, revision, state, is_active, request_version from plans"):
    print(" ", row)
print("\nweeks:")
for row in conn.execute("select id, week_key, version from week_requests"):
    print(" ", row)
print("\nprofile:")
for row in conn.execute("select version, document_json from family_profile"):
    doc = json.loads(row[1])
    print(" v", row[0], "members:", [(m["label"], m["kcal_target"]) for m in doc["members"]],
          "tools:", len(doc["available_tool_ids"]), "no_repeat:", doc["no_repeat_days"])
print("\nshopping_checks:", conn.execute("select count(*) from shopping_checks").fetchone())
print("stores:", conn.execute("select count(*) from stores").fetchone())
print("price_observations:", conn.execute("select count(*) from price_observations").fetchone())
