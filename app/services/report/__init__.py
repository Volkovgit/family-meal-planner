"""Представление меню и закупки (снимок → PDF/текст)."""
from app.services.report.renderer import (
    download_name,
    menu_cache_name,
    render_html,
    render_pdf,
    render_shopping_html,
    render_shopping_pdf,
    render_text,
    shopping_cache_name,
    shopping_checksum,
    shopping_download_name,
    snapshot_checksum,
)

__all__ = [
    "download_name",
    "menu_cache_name",
    "render_html",
    "render_pdf",
    "render_shopping_html",
    "render_shopping_pdf",
    "render_text",
    "shopping_cache_name",
    "shopping_checksum",
    "shopping_download_name",
    "snapshot_checksum",
]
