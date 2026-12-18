"""CLI-команды опроса, меню и отчётов: mp profile/plan/report."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import typer
from sqlalchemy.orm import Session, sessionmaker

from app.commands.common import database_factory
from app.db.session import session_scope
from app.log import get_logger
from app.text import quantity

log = get_logger(__name__)

profile_app = typer.Typer(help="Профиль семьи и анкета недели.")
plan_app = typer.Typer(help="Подбор и хранение меню.")
report_app = typer.Typer(help="PDF-отчёты.")


def _factory() -> sessionmaker[Session]:
    return database_factory()


@profile_app.command("init")
def profile_init(file: Path = typer.Option(..., "--file", exists=True,
                                           help="JSON FamilyProfile")) -> None:
    """Сохранить профиль семьи из JSON."""
    from app.services.contracts import FamilyProfile
    from app.services.profile.service import ProfileService

    profile = FamilyProfile.model_validate_json(file.read_text(encoding="utf-8"))
    with session_scope(_factory()) as s:
        svc = ProfileService(s)
        svc.save_profile(profile, expected_version=svc.get_profile_version())
    typer.echo("Профиль сохранён")


@profile_app.command("show")
def profile_show() -> None:
    """Показать профиль."""
    from app.services.profile.service import ProfileService

    with session_scope(_factory()) as s:
        profile = ProfileService(s).get_profile()
    if profile is None:
        typer.echo("Профиль не задан")
        raise typer.Exit(code=1)
    typer.echo(profile.model_dump_json(indent=2))


@profile_app.command("week")
def profile_week(
    week_key: str | None = typer.Option(None, "--week", help="ISO-неделя или ключ сохранённого периода"),
    start_date: str | None = typer.Option(None, "--start-date", help="Дата начала YYYY-MM-DD"),
    duration_days: int = typer.Option(7, "--duration-days", help="7 или ровно 31 день"),
    meals_per_day: int = typer.Option(3, "--meals-per-day", min=3, max=6, help="Приёмов пищи в день (3–6)"),
    snacks_per_day: int = typer.Option(0, "--snacks-per-day", min=0, max=3, help="Перекусов в день (0–3)"),
    snack_max_kcal: str | None = typer.Option(None, "--snack-max-kcal", help="Лимит ккал на один перекус"),
) -> None:
    """Создать анкету периода из профиля (on_hand пустые)."""
    from decimal import Decimal, InvalidOperation

    from app.services.profile.service import ProfileService

    if (week_key is None) == (start_date is None):
        raise typer.BadParameter("Укажите либо --week, либо --start-date")
    if week_key is not None and duration_days != 7:
        raise typer.BadParameter("Для выбора длительности используйте --start-date")
    limit: Decimal | None = None
    if snack_max_kcal is not None:
        try:
            limit = Decimal(snack_max_kcal.strip().replace(",", "."))
        except InvalidOperation as exc:
            raise typer.BadParameter("--snack-max-kcal: нужно положительное число ккал") from exc
        if not limit.is_finite() or limit <= 0:
            raise typer.BadParameter("--snack-max-kcal: нужно положительное число ккал")
    if snacks_per_day > 0 and limit is None:
        raise typer.BadParameter("При --snacks-per-day > 0 укажите --snack-max-kcal")

    with session_scope(_factory()) as s:
        try:
            request = ProfileService(s).new_week_request(
                week_key,
                start_date=date.fromisoformat(start_date) if start_date is not None else None,
                duration_days=duration_days,
                meals_per_day=meals_per_day,
                snacks_per_day=snacks_per_day,
                snack_max_kcal=limit,
            )
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        ProfileService(s).save_week_request(request)
    typer.echo(request.model_dump_json(indent=2))


@plan_app.command("generate")
def plan_generate(
    week_key: str = typer.Option(..., "--week"),
    save: bool = typer.Option(False, "--save", help="Сохранить результат"),
) -> None:
    """Составить меню недели (офлайн, из снимков)."""
    from app.services.planner.service import PlannerService

    with session_scope(_factory()) as s:
        result = PlannerService(s).generate_for_week(week_key)
        typer.echo(f"Статус: {result.status}")
        for reason in result.reasons:
            typer.echo(f"  - {reason}")
        if save and result.plan is not None:
            plan_id = PlannerService(s).save_plan(
                result, expected_request_version=int(result.diagnostics["request_version"])
            )
            typer.echo(f"План #{plan_id} сохранён и принят")
        elif save and result.draft is not None:
            draft_id = PlannerService(s).save_draft(result)
            typer.echo(f"Черновик #{draft_id} сохранён, принять его пока нельзя")


@plan_app.command("show")
def plan_show(week_key: str = typer.Option(..., "--week")) -> None:
    """Показать активный план недели."""
    from app.services.planner.service import PlannerService

    with session_scope(_factory()) as s:
        plan = PlannerService(s).get_active_plan(week_key)
    if plan is None:
        typer.echo("Активного плана нет")
        raise typer.Exit(code=1)
    request = plan.request_snapshot
    typer.echo(
        f"Меню {request.start_date} — {request.end_date}, "
        f"{request.duration_days} дней, ревизия {plan.revision}"
    )
    from app.services.shopping.requirements import shopping_list_for

    for item in shopping_list_for(plan).items:
        typer.echo(f"{item.name}: {quantity(item.quantity, item.unit)}")


@report_app.command("pdf")
def report_pdf(
    week_key: str | None = typer.Option(None, "--week"),
    plan_id: int | None = typer.Option(None, "--plan-id"),
    out: Path = typer.Option(Path("out"), "--out"),
) -> None:
    """PDF активного плана: out/week-{week_key}-rREV.pdf."""
    from app.services.planner.service import PlannerService
    from app.services.report import render_pdf

    with session_scope(_factory()) as s:
        service = PlannerService(s)
        document = service.get_document(plan_id) if plan_id is not None else (
            service.get_active_plan(week_key) if week_key else None
        )
    if document is None:
        raise typer.BadParameter("Укажите существующий --plan-id или --week")
    key = document.request_snapshot.week_key
    revision = getattr(document, "revision", "draft")
    target = out / f"week-{key}-r{revision}.pdf"
    render_pdf(document, target)
    typer.echo(f"PDF: {target}")


@profile_app.command("request")
def save_request(
    file: Path = typer.Option(..., "--file", exists=True),
    expected_version: int | None = typer.Option(None, "--expected-version"),
) -> None:
    """Сохранить ответы недели из JSON; семью автоматически взять из настроек."""
    from app.services.contracts import MenuPeriod, MenuRequest
    from app.services.profile.service import ProfileService

    with session_scope(_factory()) as session:
        service = ProfileService(session)
        payload = json.loads(file.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise typer.BadParameter("Анкета должна быть JSON-объектом")
        if "start_date" in payload:
            period = MenuPeriod.model_validate({
                key: payload[key] for key in ("start_date", "duration_days") if key in payload
            })
            if "week_key" in payload and payload["week_key"] != period.key:
                raise typer.BadParameter("Ключ анкеты не соответствует периоду")
            payload["week_key"] = period.key
        week_key = payload["week_key"]
        stored = service.get_week_request(week_key)
        current = stored[0] if stored else service.new_week_request(week_key)
        document = service.with_current_profile(MenuRequest.model_validate({
            **current.model_dump(), **payload,
        }))
        if service.get_week_request(document.week_key) and expected_version is None:
            raise typer.BadParameter("Для правки существующей анкеты нужен --expected-version")
        service.save_week_request(document, expected_version=expected_version)
    typer.echo("Анкета сохранена")


@plan_app.command("confirm-home")
def confirm_home(
    draft_id: int = typer.Option(..., "--draft-id"),
    accept: bool = typer.Option(False, "--accept"),
) -> None:
    """Подтвердить домашние количества сохранённого черновика без нового поиска."""
    from app.services.planner.service import PlannerService

    with session_scope(_factory()) as session:
        service = PlannerService(session)
        result = service.confirm_draft_home(draft_id)
        typer.echo(f"Статус: {result.status}")
        if accept and result.status == "ready":
            typer.echo(f"Принят план #{service.save_plan(result)}")


@plan_app.command("replace")
def replace(
    plan_id: int = typer.Option(..., "--plan-id"),
    day: int = typer.Option(..., "--day", min=0, max=30),
    meal: str = typer.Option(..., "--meal"),
    meal_index: int = typer.Option(0, "--meal-index", min=0, max=3),
    recipe_id: int = typer.Option(..., "--recipe-id"),
    portions: Path = typer.Option(..., "--portions-file", exists=True),
    accept: bool = typer.Option(False, "--accept"),
    slot_index: int = typer.Option(0, "--slot-index", min=0, max=3, help="Индекс доп. приёма или перекуса"),
) -> None:
    """Проверить замену; portions-file содержит JSON {member_id: servings}."""
    import json
    from decimal import Decimal

    from app.services.contracts import ALL_MEALS
    from app.services.planner.service import PlannerService

    if meal not in ALL_MEALS:
        raise typer.BadParameter("--meal: zavtrak, obed, uzhin, priem или perekus")
    member_servings = {
        key: Decimal(str(value))
        for key, value in json.loads(portions.read_text(encoding="utf-8")).items()
    }
    with session_scope(_factory()) as session:
        service = PlannerService(session)
        result = service.replace_entry(
            plan_id, day, meal, recipe_id, member_servings,
            slot_index=slot_index if slot_index else meal_index,
        )
        typer.echo(f"Статус: {result.status}")
        for reason in result.reasons:
            typer.echo(reason)
        if accept and result.status == "ready":
            typer.echo(f"Принята ревизия #{service.save_plan(result)}")
        elif result.draft:
            typer.echo(f"Черновик #{service.save_draft(result)}")


@plan_app.command("check")
def shopping_check(
    plan_id: int = typer.Option(..., "--plan-id"),
    ingredient_id: int = typer.Option(..., "--ingredient-id"),
    bought: bool = typer.Option(True, "--bought/--not-bought"),
) -> None:
    """Отметить покупку в сохранённом списке продуктов."""
    from app.services.planner.service import PlannerService

    with session_scope(_factory()) as session:
        PlannerService(session).set_shopping_check(plan_id, ingredient_id, bought)
    typer.echo("Отметка сохранена")


