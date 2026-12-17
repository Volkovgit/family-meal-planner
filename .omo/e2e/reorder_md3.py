from pathlib import Path

p = Path(".omo/e2e/findings-browser.md")
text = p.read_text(encoding="utf-8")

start = text.index("### [ВЫСОКИЙ] «История снимков»")
nxt = len(text)
for marker in ("\n---\n\n### [", "\n---\n\n## "):
    idx = text.find(marker, start)
    if idx != -1:
        nxt = min(nxt, idx)
block = text[start:nxt]
text = text[:start] + text[nxt:]

anchor = "### [СРЕДНИЙ] Конфликт версий"
i = text.index(anchor)
text = text[:i] + block + "\n---\n\n" + text[i:]
p.write_text(text, encoding="utf-8")

import re
for m in re.finditer(r"^### \[(.+?)\] (.+)$", text, re.M):
    print(" -", m.group(1), "|", m.group(2)[:60])
