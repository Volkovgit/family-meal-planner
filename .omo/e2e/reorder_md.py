from pathlib import Path

p = Path(".omo/e2e/findings-browser.md")
text = p.read_text(encoding="utf-8")
start = text.index("### [СРЕДНИЙ] `config.toml` с BOM")
end = text.index("### [ВЫСОКИЙ] «История снимков»")
block = text[start:end]
text = text[:start] + text[end:]
anchor = "### [НИЗКИЙ] Нет визуального индикатора"
i = text.index(anchor)
text = text[:i] + block + text[i:]
p.write_text(text, encoding="utf-8")
print("ok", len(text))
