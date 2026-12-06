"""Генератор меню (M3): порции, проверки, поиск, сервис."""
from app.services.planner.portions import build_entry, portion_grid, scale_allowed
from app.services.planner.search import generate
from app.services.planner.service import PlannerService
from app.services.planner.validate import validate_menu

__all__ = [
    "PlannerService",
    "build_entry",
    "generate",
    "portion_grid",
    "scale_allowed",
    "validate_menu",
]
