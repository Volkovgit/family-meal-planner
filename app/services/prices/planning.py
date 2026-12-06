"""Явный ценовой сценарий; основной планировщик этот модуль не вызывает.

Использует настоящие магазин, бюджет и снимок цен. Наследует проверки меню,
неизменяемые ревизии и транзакционное принятие, не дублируя их реализацию.
"""
from __future__ import annotations

from app.services.contracts import PlanResult, PriceSnapshot
from app.services.planner.service import PlannerService


class CostService(PlannerService):
    _pricing_enabled = True

    def reprice(self, plan_id: int, prices: PriceSnapshot | None = None) -> PlanResult:
        """Переоценить тот же снимок; принять новую ревизию можно отдельно."""
        from app.services.planner.reprice import reprice

        return reprice(self, plan_id, prices)
