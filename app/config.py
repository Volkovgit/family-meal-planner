"""Конфигурация приложения: пути, константы, настройка нативных библиотек.

Настройки читаются из config.toml (если есть); значения по умолчанию
рассчитаны на запуск из корня репозитория.
"""
from __future__ import annotations

import os
import sys
import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict[str, Any] = {
    "db_path": "data/mp.db",
    "backup_dir": "data/backups",
    "backup_keep": 8,
    "log_dir": "data/logs",
    "log_level": "INFO",
    "out_dir": "out",
    "raw_dir": "data/raw",
    "imports_dir": "data/imports",
    "seed_dir": "data/seed",
    "source_checks_dir": "data/source-checks",
    "vkusvill_dir": "data/vkusvill",
    "fonts_dir": "fonts",
    "gtk_bin_dir": "gtk/bin",
    "http_timeout_s": 15.0,
    "http_retries": 3,
    "fetch_pause_s": 2.0,
    "price_max_age_days": 7,
    "automatic_price_refresh": False,
    # Доступ с других устройств локальной сети (RFC1918/link-local).
    "lan_access": False,
    # Бюджет времени подбора меню (E2E-02). Один источник истины —
    # planner_deadline_s: базовый минимум. Итоговый бюджет масштабируется
    # по числу слотов (7 дней = 21 слот, 31 день = 93 слота) и ограничен
    # planner_deadline_max_s. Жёсткого потолка 30 с больше нет.
    "planner_deadline_s": 30.0,
    "planner_deadline_per_slot_s": 1.5,
    "planner_deadline_max_s": 300.0,
    # Действует ТОЛЬКО в ценовом сценарии (явный CostService, prices is not None):
    # сколько из общего бюджета отвести на поиск в исходном бюджете B до
    # перехода к разрешённому резерву. В штатном пути без цен ключ не читается.
    "planner_budget_phase_s": 20.0,
    "beam_width": 40,
    "max_candidates_per_meal": 20,
    "algorithm_version": "1",
    "lenta_mcp_url": "https://mcp.lenta.com/mcp",
    "lenta_mcp_transport": "http",
}


@dataclass(frozen=True)
class Settings:
    root: Path = ROOT
    values: dict[str, Any] = field(default_factory=lambda: dict(DEFAULTS))

    def path(self, key: str) -> Path:
        p = Path(str(self.values[key]))
        return p if p.is_absolute() else self.root / p

    def get(self, key: str) -> Any:
        return self.values[key]


_dll_cookie: Any = None  # держит os.add_dll_directory живым (см. setup_native_libs)
_native_root: Path | None = None
_native_lock = threading.Lock()


def load_settings(config_path: Path | None = None) -> Settings:
    values = dict(DEFAULTS)
    path = config_path or Path(os.environ.get("MP_CONFIG", ROOT / "config.toml"))
    if path.exists():
        # utf-8-sig: «Блокнот» дописывает BOM, и tomllib падает на нём (E2E-08).
        try:
            user_cfg = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"config.toml: {path}: некорректный TOML или BOM — "
                "сохраните файл в UTF-8 без BOM"
            ) from exc
        for key, val in user_cfg.items():
            if key not in DEFAULTS:
                raise ValueError(f"Неизвестный ключ config.toml: {key}")
            values[key] = val
    return Settings(values=values)


def setup_native_libs(settings: Settings) -> None:
    """Подключает Pango DLL и fontconfig для WeasyPrint на Windows.

    Идемпотентно. На не-Windows платформах библиотеки берутся из системы.
    """
    global _native_root
    with _native_lock:
        if _native_root != settings.root:
            _configure_native_libs(settings)
            _native_root = settings.root


def _configure_native_libs(settings: Settings) -> None:
    gtk_bin = settings.path("gtk_bin_dir")
    if sys.platform == "win32" and gtk_bin.is_dir():
        # Cookie обязан жить вечно: сборка GC удаляет каталог из поиска DLL.
        # PATH НЕ дополняем: при gtk\bin в PATH загрузчик подхватывает наши
        # zlib1/libiconv/libintl вместо уже загруженных системных копий и
        # рендер падает с 0xc0000139/access violation. add_dll_directory
        # достаточно: cffi грузит Pango с LOAD_LIBRARY_SEARCH_DEFAULT_DIRS.
        global _dll_cookie
        if _dll_cookie is None:
            _dll_cookie = os.add_dll_directory(str(gtk_bin))
        # WeasyPrint иначе добавляет старый системный GTK3 одновременно с нашим;
        # порядок AddDllDirectory не определён, смешивание версий ломает HarfBuzz.
        os.environ["WEASYPRINT_DLL_DIRECTORIES"] = str(gtk_bin)
    fonts_dir = settings.path("fonts_dir")
    cache_dir = settings.root / "gtk" / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    conf = settings.root / "gtk" / "fonts.conf"
    conf.write_text(
        "<?xml version=\"1.0\"?>\n"
        "<!DOCTYPE fontconfig SYSTEM \"fonts.dtd\">\n"
        "<fontconfig>\n"
        f"  <dir>{escape(fonts_dir.as_posix())}</dir>\n"
        f"  <cachedir>{escape(cache_dir.as_posix())}</cachedir>\n"
        "  <match target=\"pattern\">\n"
        "    <test qual=\"any\" name=\"family\"><string>sans-serif</string></test>\n"
        "    <edit name=\"family\" mode=\"assign\" binding=\"same\">"
        "<string>DejaVu Sans</string></edit>\n"
        "  </match>\n"
        "</fontconfig>\n",
        encoding="utf-8",
    )
    os.environ.setdefault("FONTCONFIG_FILE", str(conf))
    if sys.platform == "win32":
        import ctypes

        # mingw64 Fontconfig использует MSVCRT, а Python — UCRT. os.environ
        # обновляет UCRT/WinAPI, но не уже инициализированную копию getenv MSVCRT.
        runtime = ctypes.CDLL("msvcrt.dll")
        runtime._putenv_s.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        runtime._putenv_s.restype = ctypes.c_int
        result = runtime._putenv_s(
            b"FONTCONFIG_FILE", os.environ["FONTCONFIG_FILE"].encode("utf-8"),
        )
        if result:
            raise OSError(result, "Не удалось задать FONTCONFIG_FILE для MSVCRT")


def ensure_dirs(settings: Settings) -> None:
    for key in ("backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir",
                "seed_dir", "source_checks_dir"):
        settings.path(key).mkdir(parents=True, exist_ok=True)
    settings.path("db_path").parent.mkdir(parents=True, exist_ok=True)
