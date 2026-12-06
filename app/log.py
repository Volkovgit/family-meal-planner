"""Логирование: консоль + ротируемый файл data/logs/mp.log.

Формат файла содержит время, уровень, модуль и сообщение — по логу можно
восстановить ход ошибки. setup_logging() идемпотентен.
"""
from __future__ import annotations

import logging
import logging.handlers

from app.config import Settings

_configured = False


def setup_logging(settings: Settings) -> None:
    global _configured
    if _configured:
        return
    _configured = True
    level = getattr(logging, str(settings.get("log_level")).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.setLevel(level)
    root.addHandler(console)

    log_dir = settings.path("log_dir")
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "mp.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    file_handler.setLevel(logging.DEBUG)
    root.addHandler(file_handler)

    # Шумные сторонние логгеры — только предупреждения.
    for noisy in ("httpx", "httpcore", "uvicorn.access", "weasyprint", "fontTools"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
