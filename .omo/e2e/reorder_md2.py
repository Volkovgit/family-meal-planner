from pathlib import Path

p = Path(".omo/e2e/findings-browser.md")
text = p.read_text(encoding="utf-8")


def cut(title_start: str) -> str:
    global text
    start = text.index(title_start)
    # блок заканчивается перед следующим "\n---\n\n### [" или "\n---\n\n## "
    nxt = len(text)
    for marker in ("\n---\n\n### [", "\n---\n\n## "):
        idx = text.find(marker, start)
        if idx != -1:
            nxt = min(nxt, idx)
    block = text[start:nxt]
    text = text[:start] + text[nxt:]
    return block


hist = cut("### [ВЫСОКИЙ] «История снимков»")
anchor = "### [СРЕДНИЙ] «Принятое меню» в истории"
i = text.index(anchor)
text = text[:i] + hist + "\n---\n\n" + text[i:]

bom = cut("### [СРЕДНИЙ] `config.toml` с BOM")
anchor2 = "### [НИЗКИЙ] Нет визуального индикатора"
i = text.index(anchor2)
text = text[:i] + bom + "\n---\n\n" + text[i:]

p.write_text(text, encoding="utf-8")
print("ok", len(text))
