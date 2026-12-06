"""Скачивание основной картинки рецепта тем же браузерным контекстом."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urljoin

from tools.vkusvill.browser import BrowserSession, SourceBlocked, _is_network_failure

BASE_URL = "https://vkusvill.ru/"


def _extension(body: bytes) -> str:
    if body.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return ".webp"
    if body.startswith(b"GIF8"):
        return ".gif"
    return ".jpg"


def download_image(
    session: BrowserSession, url: str, images_dir: Path, slug: str,
) -> str | None:
    """Сохранить картинку как images/<slug>.<ext>; вернуть относительный путь.

    Блокировка/недоступность источника пробрасывается как SourceBlocked: прогон
    должен остановиться, а не считать картинку «просто битой». Ответ 404 и
    битые байты не фатальны — None, рецепт сохраняется с issue.
    """
    absolute = urljoin(BASE_URL, url.strip())
    try:
        body, _content_type = session.fetch_bytes(absolute)
    except SourceBlocked:
        raise
    except Exception as exc:
        if _is_network_failure(exc):
            raise SourceBlocked(f"сеть недоступна для картинки {absolute}: "
                                f"{str(exc).splitlines()[0][:300]}") from exc
        return None
    if not body:
        return None
    images_dir.mkdir(parents=True, exist_ok=True)
    name = f"{slug}{_extension(body)}"
    temp = images_dir / f"{name}.tmp"
    temp.write_bytes(body)
    temp.replace(images_dir / name)
    return f"images/{name}"
