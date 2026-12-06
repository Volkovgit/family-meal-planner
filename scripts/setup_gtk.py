"""Скачивает Pango/GTK DLL из репозитория MSYS2 (mingw64) в gtk/bin.

WeasyPrint на Windows требует нативные библиотеки Pango. Этот скрипт
извлекает только нужные DLL без прав администратора и без установщиков.

Запуск: uv run python scripts/setup_gtk.py
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import re
import tarfile
import urllib.request
from pathlib import Path

import zstandard

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("setup_gtk")

REPO = "https://repo.msys2.org/mingw/mingw64/"
ROOT = Path(__file__).resolve().parent.parent
GTK_DIR = ROOT / "gtk"
BIN_DIR = GTK_DIR / "bin"
LOCK_FILE = ROOT / "data" / "seed" / "gtk-packages.json"

# Пакеты mingw64: pango + транзитивные зависимости DLL.
PACKAGES = [
    "mingw-w64-x86_64-glib2",
    "mingw-w64-x86_64-libffi",
    "mingw-w64-x86_64-pcre2",
    "mingw-w64-x86_64-gettext-runtime",
    "mingw-w64-x86_64-libiconv",
    "mingw-w64-x86_64-zlib",
    "mingw-w64-x86_64-pango",
    "mingw-w64-x86_64-harfbuzz",
    "mingw-w64-x86_64-fontconfig",
    "mingw-w64-x86_64-freetype",
    "mingw-w64-x86_64-fribidi",
    "mingw-w64-x86_64-libthai",
    "mingw-w64-x86_64-libdatrie",
    "mingw-w64-x86_64-graphite2",
    "mingw-w64-x86_64-libpng",
    "mingw-w64-x86_64-brotli",
    "mingw-w64-x86_64-bzip2",
    "mingw-w64-x86_64-expat",
    "mingw-w64-x86_64-cairo",
    "mingw-w64-x86_64-pixman",
    "mingw-w64-x86_64-lzo2",
    "mingw-w64-x86_64-gcc-libs",
    "mingw-w64-x86_64-libstdc++",
    "mingw-w64-x86_64-libgcc",
    "mingw-w64-x86_64-libwinpthread",
]


def fetch(url: str) -> bytes:
    log.info("GET %s", url)
    with urllib.request.urlopen(url, timeout=120) as resp:
        return resp.read()


def latest_filename(index: str, package: str) -> str:
    # В индексе '+' закодирован как %2B (libstdc++).
    encoded = package.replace("+", "%2B")
    pattern = re.compile(re.escape(encoded) + r"-(\d[^\"]*?)-any\.pkg\.tar\.zst")
    versions = sorted(set(pattern.findall(index)), key=_version_key)
    if not versions:
        raise RuntimeError(f"Пакет не найден в индексе: {package}")
    return f"{encoded}-{versions[-1]}-any.pkg.tar.zst"


def _version_key(version: str) -> list[int]:
    # Сравнение по числовым сегментам: 2.84.0-1 > 2.9.0-3
    return [int(s) if s.isdigit() else 0 for s in re.split(r"[.\-]", version)]


def extract_dlls(archive: bytes, dest: Path) -> int:
    data = zstandard.ZstdDecompressor().decompress(archive, max_output_size=512 * 1024 * 1024)
    count = 0
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            name = member.name
            if name.startswith("mingw64/bin/") and name.endswith(".dll"):
                target = dest / Path(name).name
                src = tar.extractfile(member)
                if src is not None:
                    target.write_bytes(src.read())
                    count += 1
    return count


def main() -> None:
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--refresh-lock", action="store_true",
                         help="Явно обновить проверенные версии и SHA-256 пакетов")
    args = options.parse_args()
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    if args.refresh_lock:
        index = fetch(REPO).decode("utf-8", "replace")
        packages = [{"filename": latest_filename(index, package)} for package in PACKAGES]
    else:
        packages = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    total = 0
    for package in packages:
        filename = package["filename"]
        archive = fetch(REPO + filename)
        digest = hashlib.sha256(archive).hexdigest()
        if not args.refresh_lock and digest != package["sha256"]:
            raise RuntimeError(f"SHA-256 не совпадает: {filename}")
        package["sha256"] = digest
        n = extract_dlls(archive, BIN_DIR)
        total += n
        log.info("%s -> %d DLL", filename, n)
    if args.refresh_lock:
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOCK_FILE.write_text(json.dumps(packages, indent=2) + "\n", encoding="utf-8")
    log.info("Готово: %d DLL в %s", total, BIN_DIR)


if __name__ == "__main__":
    main()
