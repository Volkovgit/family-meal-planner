from __future__ import annotations

import json

d = json.load(open(".omo/e2e/scenario_nav_and_steps.json", encoding="utf-8"))
for e in d["events"]:
    lab = e.get("label", "")
    if lab.startswith("навигация"):
        print(f"\n## {lab} ({e['url'].split('8012')[-1]})")
        for link in e["ссылки"]:
            print(f"   {link['text']} -> {link['href']}")
        print("   одинаковые href:", e["одинаковые href"])
    elif lab.startswith("шаг"):
        print(f"\n## {lab}: {e['eyebrow']}")
        for item in e["пункты"]:
            print("   ", item)
    elif lab.startswith("повторы"):
        print("\n## повторы:")
        print(json.dumps(e["по страницам"], ensure_ascii=False, indent=1))
    elif lab.startswith("блок порций"):
        print("\n## блок порций:\n", e["текст"][:600])
    elif lab.startswith("режим пользователя"):
        print("\n## админ-строка видна в режиме пользователя:", e["видна"])
