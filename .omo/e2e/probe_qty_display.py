from __future__ import annotations

import re
import urllib.request

html = urllib.request.urlopen("http://127.0.0.1:8012/shopping?week=2031-W07").read().decode("utf-8")
text = re.sub(r"<[^>]+>", " ", html)
text = re.sub(r"[ \t]+", " ", text)
found = re.findall(r"Купить ([0-9.]+) (g|ml|pcs)", text)
long_tails = [(q, u) for q, u in found if "." in q and len(q.split(".")[1]) > 2]
print("всего позиций:", len(found))
print("с длинным десятичным хвостом:", len(long_tails))
for q, u in long_tails[:12]:
    print("  ", q, u)
