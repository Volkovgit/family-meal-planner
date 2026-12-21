"""Экран результата при таймауте: явный текст «по времени» и повтор (E2E-02)."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "web" / "templates"


def _request() -> SimpleNamespace:
    return SimpleNamespace(
        state=SimpleNamespace(csrf_token="token"), cookies=SimpleNamespace(get=lambda key: None),
        url=SimpleNamespace(path="/"),
    )


def _render(**extra: object) -> str:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    env.filters["money"] = lambda value: "—" if value is None else f"{value / 100:.2f}"
    env.filters["moscow_time"] = lambda value: str(value)
    env.filters["russian_date"] = lambda value: value.strftime("%d.%m.%Y")
    env.filters["days_word"] = lambda value: f"{value} {'день' if value == 31 else 'дней'}"
    env.globals["plural_ru"] = lambda value, one, few, many: many
    env.globals["asset_url"] = lambda name: f"/static/{name}"
    template = env.get_template("generate_result.html")
    period = SimpleNamespace(
        duration_days=31, slot_count=93, start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 31),
    )
    context: dict[str, object] = {
        "result": {
            "status": "timed_out",
            "reasons": [
                "Расчёт прерван по времени: собрано 66 из 93 приёмов. Это черновик.",
                "Время поиска истекло. Повторите расчёт; ограничения остаются без изменений.",
            ],
        },
        "req": period,
        "week": "2026-12-01-P31",
        "version": 3,
        "current_version": 3,
        "request": _request(),
    }
    context.update(extra)
    return template.render(**context)


def test_timed_out_screen_says_time_and_partial_count() -> None:
    html = _render()
    assert "Расчёт прерван по времени" in html
    assert "66 из 93" in html
    # Число приёмов не теряется в заголовке и подписи (R1-приёмка: «из приёма»).
    assert "из приёма" not in html
    assert "66 из 93 приёмов" in html
    # Слова «время» пользователь видит явно.
    assert "время" in html.lower()
    # Кнопка повтора и никакого «Принять».
    assert "Повторить расчёт" in html
    assert "Принять меню" not in html
    # Старая формулировка «меню не составлено» не используется для таймаута.
    assert "Меню не составлено" not in html


def test_survey_warns_about_long_month_calculation() -> None:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    env.filters["money"] = lambda value: "—" if value is None else f"{value / 100:.2f}"
    env.globals["asset_url"] = lambda name: f"/static/{name}"
    template = env.get_template("survey.html")
    period = SimpleNamespace(
        duration_days=31, slot_count=93, start_date=date(2026, 12, 1),
        menu_excluded_ingredient_ids=[], desired_ingredient_ids=[],
        members=[], day_label=lambda day: f"День {day + 1}",
    )
    html = template.render(
        step=3, week="2026-12-01-P31", version=1, req=period, request=_request(),
        ingredient_names={}, ingredients=[], ingredient_groups={},
        ingredient_picker=lambda *args, **kwargs: "",
    )
    assert "до 1–2 минут" in html
    assert '<form method="post" action="/survey/2026-12-01-P31" data-generating-form>' in html
    assert '<button name="action" value="generate" data-generating-submit>Рассчитать меню</button>' in html

    for step, action in ((1, "save"), (2, "skip")):
        step_html = template.render(
            step=step, week="2026-12-01-P31", version=1, req=period, request=_request(),
            ingredient_names={}, ingredients=[], ingredient_groups={},
            ingredient_picker=lambda *args, **kwargs: "",
        )
        assert 'data-generating-form' not in step_html
        assert 'data-generating-submit' not in step_html
        assert f'value="{action}"' in step_html


def test_retry_form_marks_generation_loader() -> None:
    html = _render()
    assert '<form method="post" action="/generate" data-generating-form>' in html
    assert "<button data-generating-submit>🔄 Повторить расчёт</button>" in html
