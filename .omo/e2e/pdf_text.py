"""Извлечение текста из PDF меню (кейс 9)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import fitz

for path in (".omo/e2e/case09-menu.pdf", ".omo/e2e/case09-shopping.pdf"):
    p = Path(path)
    if not p.exists():
        print("НЕТ ФАЙЛА:", path)
        continue
    doc = fitz.open(p)
    text = "\n".join(page.get_text() for page in doc)
    print(f"\n########## {path} · страниц {doc.page_count} · байт {p.stat().st_size}")
    print("ПЕРВЫЕ 1200 СИМВОЛОВ:\n", text[:1200])
    print("\nПОСЛЕДНИЕ 600:\n", text[-600:])
    print("\nпустых страниц:", sum(1 for pg in doc if not pg.get_text().strip()))
    print("строк:", len([ln for ln in text.splitlines() if ln.strip()]))
    Path(f"{path}.txt").write_text(text, encoding="utf-8")
    doc.close()
