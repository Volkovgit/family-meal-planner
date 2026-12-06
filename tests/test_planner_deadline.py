"""Бюджет времени планировщика: масштабирование по слотам и таймаут (E2E-02)."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.config import DEFAULTS
from app.services.planner.search import TIMEOUT_REASON, effective_deadline_s, generate
from app.services.planner.service import PlannerService
from app.services.profile.service import ProfileService
from tests.factories import make_ingredient
from tests.test_periods import seed_period_catalog
from tests.test_planner import _fixed_cost_catalog


def test_effective_deadline_scales_by_slots() -> None:
    per_slot = float(DEFAULTS["planner_deadline_per_slot_s"])
    base = float(DEFAULTS["planner_deadline_s"])
    limit = float(DEFAULTS["planner_deadline_max_s"])
    # 7 дней = 21 слот, 31 день = 93 слота.
    assert effective_deadline_s(21) == pytest.approx(min(max(base, per_slot * 21), limit))
    assert effective_deadline_s(93) == pytest.approx(min(max(base, per_slot * 93), limit))
    assert effective_deadline_s(21) == pytest.approx(31.5)
    assert effective_deadline_s(93) == pytest.approx(139.5)
    # Месяц получает заметно больший бюджет, чем неделя и чем прежний потолок 30 с.
    assert effective_deadline_s(93) > effective_deadline_s(21) > 30.0
    # Верхний потолок соблюдается.
    assert effective_deadline_s(10_000) == pytest.approx(limit)


def test_effective_deadline_uses_actual_settings_not_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """R2: бюджет считается из config.toml/MP_CONFIG, а не из DEFAULTS.

    Раньше `effective_deadline_s` читал хостовые `DEFAULTS`, поэтому правка
    `config.toml` молча игнорировалась (меню собиралось за 2,4 с при бюджете 0,6 с).
    """
    path = tmp_path / "config.toml"
    path.write_text(
        "planner_deadline_s = 0.3\n"
        "planner_deadline_per_slot_s = 0.01\n"
        "planner_deadline_max_s = 0.6\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MP_CONFIG", str(path))
    # 93 слота × 0,01 = 0,93 с, ограничено потолком 0,6 с; базовый минимум 0,3 с.
    assert effective_deadline_s(93) == pytest.approx(0.6)
    assert effective_deadline_s(21) == pytest.approx(0.3)
    assert effective_deadline_s(93) < 1.0  # прежние дефолты дали бы 139,5 с


def test_configured_deadline_is_not_clipped_to_thirty_seconds(
    session: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Сигнал из конфига больше 30 с реально доходит до поиска и не режется."""
    seen: list[float] = []

    def fake_generate(request, recipes, ingredients, **kwargs):  # type: ignore[no-untyped-def]
        seen.append(kwargs["deadline_s"])
        return generate(
            request=request, recipes=recipes, ingredients=ingredients,
            deadline_s=0.0,  # сразу timed_out — проверяем только переданный бюджет
            beam_width=kwargs.get("beam_width", 40),
            max_candidates_per_meal=kwargs.get("max_candidates_per_meal", 20),
            tools=kwargs.get("tools"),
        )

    monkeypatch.setitem(DEFAULTS, "planner_deadline_s", 50.0)
    monkeypatch.setitem(DEFAULTS, "planner_deadline_per_slot_s", 1.5)
    monkeypatch.setattr("app.services.planner.service.generate", fake_generate)
    seed_period_catalog(session)
    profiles = ProfileService(session)
    request = profiles.new_week_request(start_date=date(2026, 12, 28), duration_days=31)
    profiles.save_week_request(request)
    PlannerService(session).generate_for_week(request.week_key)
    # 93 слота × 1,5 с = 139,5 с: прежний потолок 30 с не применяется.
    assert seen and seen[0] > 100.0


def test_timeout_reports_elapsed_budget_and_partial_count(
    session: Session,
) -> None:
    seed_period_catalog(session)
    profiles = ProfileService(session)
    request = profiles.new_week_request(start_date=date(2026, 12, 28), duration_days=7)
    profiles.save_week_request(request)
    result = PlannerService(session).generate_for_week(request.week_key, deadline_s=0.01)
    assert result.status == "timed_out"
    assert result.draft is not None
    assert any("время" in reason.lower() for reason in result.reasons)
    assert any("собрано" in reason and "из 21 приёма" in reason for reason in result.reasons)
    assert any("7 дней" in reason or "21 день" in reason for reason in result.reasons)
    assert not any("21 дней" in reason for reason in result.reasons)
    assert result.diagnostics["stop_reason"] == "timed_out"
    assert int(result.diagnostics["slot_count"]) == 21


def test_negative_deadline_is_immediate_timeout_unpriced(monkeypatch: pytest.MonkeyPatch) -> None:
    """deadline ≤ 0 — «время вышло», а не скрытый повтор с бюджетом по умолчанию."""
    from tests.test_planner import _fixed_request

    base = 1000.0
    offsets = iter([0.0, 5.0, 10.0])
    monkeypatch.setattr(
        "app.services.planner.search.time.monotonic", lambda: base + next(offsets, 10.0),
    )
    result = generate(
        request=_fixed_request(),
        recipes=_fixed_cost_catalog(), ingredients={1: make_ingredient()},
        deadline_s=-1.0,
    )
    assert result.status == "timed_out"
    assert TIMEOUT_REASON in result.reasons


def test_one_week_generation_status_matches_previous_contract(session: Session) -> None:
    """7-дневный расчёт остаётся готовым (не медленнее прежнего по числу слотов)."""
    seed_period_catalog(session)
    profiles = ProfileService(session)
    request = profiles.new_week_request(start_date=date(2026, 12, 28), duration_days=7)
    profiles.save_week_request(request)
    result = PlannerService(session).generate_for_week(request.week_key)
    assert result.status == "ready", result.reasons
    assert result.plan is not None and len(result.plan.entries) == 21
    assert int(result.diagnostics["slot_count"]) == 21
