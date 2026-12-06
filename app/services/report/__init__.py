"""Представление меню и закупки (снимок → PDF/текст)."""
from app.services.report.renderer import (
    render_html,
    render_pdf,
    render_shopping_html,
    render_shopping_pdf,
    render_text,
)

__all__ = [
    "render_html",
    "render_pdf",
    "render_shopping_html",
    "render_shopping_pdf",
    "render_text",
]
