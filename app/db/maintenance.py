"""Межпроцессная блокировка локального сервера и восстановления SQLite."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import portalocker


@contextmanager
def application_lock(db_path: Path, *, shared: bool = False) -> Iterator[None]:
    """Общая блокировка работы с БД; обслуживание требует эксклюзивного доступа."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = db_path.with_suffix(db_path.suffix + ".lock")
    flags = (portalocker.LOCK_SH if shared else portalocker.LOCK_EX) | portalocker.LOCK_NB
    lock = portalocker.Lock(str(lock_path), mode="a", timeout=0, flags=flags)
    try:
        lock.acquire()
    except portalocker.exceptions.LockException as exc:
        raise RuntimeError(
            "База используется приложением или обслуживается: сначала остановите сервер и CLI-команды"
        ) from exc
    try:
        yield
    finally:
        lock.release()
