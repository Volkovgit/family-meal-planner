"""Локальный процесс: профиль → анкета → сохранённый черновик → меню → закупка.

Страницы серверные (Jinja2 + HTMX). Все данные — через сервисы ядра,
те же функции доступны из CLI.
"""
from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import FormData

from app.config import load_settings
from app.db.models import PlanRow, PriceObservationRow, StoreRow, WeekRequestRow
from app.db.session import session_scope
from app.errors import BadInputError
from app.log import get_logger
from app.services.contracts import (
    FamilyProfile,
    Ingredient,
    LocationQuery,
    Meal,
    MenuDraft,
    MenuEntry,
    MenuPeriod,
    MenuPlan,
    MenuRequest,
    Nutrients,
    PlanResult,
    PriceObservation,
    Recipe,
    RecipeNutrition,
    SourceRef,
    StoreContext,
    StoreProduct,
    Tool,
)
from app.services.planner.filtering import filter_recipes
from app.services.planner.service import PlannerService
from app.services.prices.lenta_mcp import LentaMcpClient, LentaMcpError, LentaPriceSource
from app.services.prices.service import PricesService
from app.services.profile.service import ProfileService
from app.services.recipes.seed_tools import SEED_TOOL_PRESETS, seed
from app.services.recipes.service import CatalogService
from app.services.recipes.tags import tag_label
from app.services.shopping.requirements import shopping_list_for
from app.web.forms import (
    integer,
    profile_from_form,
    recipe_from_form,
    text,
    week_from_form,
)
from app.web.preferences import ingredient_groups
from app.web.security import posted_form

log = get_logger(__name__)
router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))
Posted = Annotated[FormData, Depends(posted_form)]


def money(value: int | None) -> str:
    return "—" if value is None else f"{Decimal(value) / 100:.2f}"


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def moscow_time(value: datetime) -> str:
    return value.astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M МСК")


def _moscow_datetime(value: str | datetime | None) -> datetime | None:
    """Момент создания ревизии в московском времени; испорченное значение — None."""
    moment: datetime | None
    if isinstance(value, datetime):
        moment = value
    elif value is None:
        return None
    else:
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(ZoneInfo("Europe/Moscow"))


def russian_date(value: datetime | date) -> str:
    """Дата по-русски: «06.12.2026» (E2E-28)."""
    return value.strftime("%d.%m.%Y")


_UNITS = {
    "g": ("г", "г", "г"),
    "ml": ("мл", "мл", "мл"),
    "pcs": ("шт.", "шт.", "шт."),
}


def _unit_plural(unit: str, count: Decimal) -> str:
    forms = _UNITS.get(unit, (unit, unit, unit))
    if count % 1 != 0:
        return forms[2]
    remainder_100 = int(count) % 100
    if 11 <= remainder_100 <= 14:
        return forms[2]
    remainder_10 = int(count) % 10
    if remainder_10 == 1:
        return forms[0]
    if 2 <= remainder_10 <= 4:
        return forms[1]
    return forms[2]


def quantity(value: Decimal | None, unit: str) -> str:
    """Количество с единицей и без «хвостов» Decimal: «1,5 кг», «400 г», «2 шт.» (E2E-11)."""
    if value is None:
        return "—"
    amount = Decimal(value)
    if amount == amount.to_integral_value():
        number = f"{int(amount):,}".replace(",", "\u00a0")
    else:
        trimmed = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).normalize()
        number = f"{trimmed:f}".replace(".", ",")
    return f"{number}\u00a0{_unit_plural(unit, amount)}"


def plural_ru(value: int, one: str, few: str, many: str) -> str:
    """Русское склонение: plural_ru(31, 'день', 'дня', 'дней')."""
    remainder_100 = abs(value) % 100
    remainder_10 = abs(value) % 10
    if 11 <= remainder_100 <= 14:
        return many
    if remainder_10 == 1:
        return one
    if 2 <= remainder_10 <= 4:
        return few
    return many


def days_word(value: int) -> str:
    """«7 дней», «31 день» (E2E-19)."""
    return f"{value} {plural_ru(value, 'день', 'дня', 'дней')}"


def portions_word(value: Decimal | None) -> str:
    """«1 порция», «4 порции», «5 порций» (E2E-20)."""
    if value is None:
        return "—"
    number = f"{Decimal(value).normalize():f}".replace(".", ",")
    whole = Decimal(value)
    word = plural_ru(int(whole), "порция", "порции", "порций") if whole % 1 == 0 else "порции"
    return f"{number}\u00a0{word}"


def _asset_urls(static_dir: Path) -> dict[str, str]:
    return {
        name: f"/static/{name}?v={hashlib.sha256((static_dir / name).read_bytes()).hexdigest()}"
        for name in ("forms.js", "styles.css")
    }


templates.env.filters["money"] = money
templates.env.filters["moscow_time"] = moscow_time
templates.env.filters["quantity"] = quantity
templates.env.filters["plural_ru"] = plural_ru
templates.env.filters["days_word"] = days_word
templates.env.filters["portions_word"] = portions_word
templates.env.filters["russian_date"] = russian_date
# Те же форматтеры доступны как функции: часть шаблонов вызывает их напрямую.
templates.env.globals.update(
    quantity=quantity, plural_ru=plural_ru, days_word=days_word, portions_word=portions_word,
)
templates.env.globals["fingerprint"] = fingerprint
templates.env.globals["asset_url"] = _asset_urls(Path(__file__).parent.parent / "static").__getitem__
templates.env.globals["menu_period"] = MenuPeriod.from_key
templates.env.globals["tag_label"] = tag_label


def _factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.session_factory  # type: ignore[no-any-return]


def _week() -> str:
    iso = datetime.now(ZoneInfo("Europe/Moscow")).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _period_or_current(week: str | None, unknown: bool = False) -> tuple[str, bool]:
    """Проверить ключ периода до рендера (E2E-05).

    Возвращает (ключ, подставили_ли_текущий). Кривой `?week=` не должен давать
    400 или страницу ошибки: показываем текущий период и плашку.
    """
    if week:
        try:
            return MenuPeriod.from_key(week).key, unknown
        except ValueError:
            log.info("web: неизвестный период %r, показан текущий", week)
            return _week(), True
    return _week(), unknown


def _week_or_home(week: str | None) -> tuple[str, RedirectResponse | None]:
    """Валидный ключ периода либо редирект на главную с текущим периодом (E2E-05)."""
    key, fallback = _period_or_current(week)
    if fallback:
        return key, _redirect(f"/?{urlencode({'week': key, 'period_unknown': 1})}#new-calculation")
    return key, None


def _redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def _version(actual: int | None, expected: int) -> None:
    if (actual or 0) != expected:
        raise HTTPException(409, "Конфликт версий: данные изменились. Обновите страницу.")


def _with_profile_or_snapshot(service: ProfileService, document: MenuRequest) -> MenuRequest:
    """Актуальная семья, если она задана в настройках; иначе — семья из самой анкеты.

    Простой поток (`/start`, `generate_quick_menu`) сохраняет анкету недели без
    строки профиля семьи, поэтому `with_current_profile` для такой анкеты кидает
    `ValueError`. Для просмотра анкеты/кандидатов это не ошибка: показываем то,
    что сохранено в самой анкете. Генерация по-прежнему требует профиль —
    `PlannerService.generate_for_week` остаётся источником `invalid_request`.
    """
    try:
        return service.with_current_profile(document)
    except ValueError:
        return document


def _request(service: ProfileService, week: str) -> tuple[MenuRequest, int]:
    found = service.get_week_request(week)
    if found is None:
        raise HTTPException(404, "Анкета недели не найдена")
    document, version = found
    return _with_profile_or_snapshot(service, document), version


def _week_start(service: ProfileService, week: str) -> RedirectResponse:
    profile = service.get_profile()
    if profile is None or not profile.members:
        return _redirect("/setup")
    return _redirect(f"/?{urlencode({'week': week})}#new-calculation")


def _has_price_data(document: MenuPlan | MenuDraft) -> bool:
    """Документ пришёл из явного ценового пути (архивная котировка или снимок)."""
    quote = document.basket_quote if isinstance(document, MenuPlan) else document.quote
    return document.price_snapshot is not None or quote is not None


def _guard_priced_document(document: MenuPlan | MenuDraft) -> None:
    """Обычный веб-поток не принимает и не переоценивает ценовые документы.

    Ценовой черновик создаётся явно (`mp prices reprice`); принятие — тоже явно,
    иначе основная ветка молча лишила бы его котировки (07 §5, шаг 6).
    """
    if _has_price_data(document):
        raise BadInputError(
            "Это меню рассчитано с ценами. В обычном режиме его нельзя принять или заменить — "
            "составьте меню без цен."
        )


def _stores(session: Session) -> list[StoreContext]:
    prices = PricesService(session)
    return [prices.get_store(row.id) for row in session.scalars(select(StoreRow).order_by(StoreRow.id))]


def _form_context(session: Session) -> dict[str, Any]:
    catalog = CatalogService(session)
    ingredients = catalog.list_ingredients()
    return {
        "tools": catalog.list_tools(), "ingredients": ingredients,
        "ingredient_groups": ingredient_groups(ingredients),
        "presets": SEED_TOOL_PRESETS,
    }


def _draft_version(service: PlannerService, plan_id: int, expected: int) -> None:
    metadata = service.get_metadata(plan_id)
    if metadata["state"] != "draft":
        raise HTTPException(409, "Этот черновик уже принят или заменён")
    _version(int(metadata["request_version"]), expected)


@router.get("/", response_class=HTMLResponse)
def index(request: Request, week: str | None = None, period_unknown: bool = False) -> HTMLResponse:
    week, period_fallback = _period_or_current(week, period_unknown)
    with session_scope(_factory(request)) as session:
        profile = ProfileService(session)
        period_start = func.json_extract(WeekRequestRow.document_json, "$.start_date")
        # Строка истории: неделя + её активный план (не больше одного — индекс
        # `idx_active_plan`) + последняя ревизия. Без плана «Принятое меню» не
        # показываем: переход по такой ссылке вёл бы в анкету (E2E-13).
        last_revision = (
            select(func.max(PlanRow.revision))
            .where(PlanRow.week_request_id == WeekRequestRow.id)
            .correlate(WeekRequestRow)
            .scalar_subquery()
        )
        weeks = session.execute(
            select(WeekRequestRow.week_key, WeekRequestRow.version,
                   PlanRow.id, PlanRow.revision, last_revision)
            .outerjoin(PlanRow, (PlanRow.week_request_id == WeekRequestRow.id) & (PlanRow.is_active == 1))
            .order_by(period_start.desc(), WeekRequestRow.week_key.desc()),
        ).all()
        context = {
            "week": week, "profile": profile.get_profile(),
            "period_fallback": period_fallback,
            "week_req": profile.get_week_request(week),
            "stats": CatalogService(session).stats(),
            "plan": PlannerService(session).get_active_plan(week),
            "weeks": weeks,
            # Последняя ревизия периода: черновик со старшей ревизией открывается,
            # остальные в списке показываем текстом «Черновик устарел» (E2E-06).
            "newest_revisions": {row.week_key: row[4] for row in weeks},
            "documents": session.execute(
                select(WeekRequestRow.week_key, PlanRow.id, PlanRow.revision, PlanRow.state)
                .join(WeekRequestRow).order_by(period_start.desc(), PlanRow.revision.desc()),
            ).all(),
        }
    return templates.TemplateResponse(request, "index.html", context)


@router.get("/setup", response_class=HTMLResponse)
def setup(request: Request) -> HTMLResponse:
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        context = _form_context(session)
        context.update(profile=service.get_profile() or FamilyProfile(),
                       version=service.get_profile_version() or 0)
    return templates.TemplateResponse(request, "setup.html", context)


@router.post("/setup")
def save_setup(request: Request, form: Posted) -> RedirectResponse:
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        version = integer(form, "version")
        _version(service.get_profile_version(), version)
        profile = profile_from_form(form, service.get_profile() or FamilyProfile(), CatalogService(session))
        service.save_profile(profile, expected_version=version)
    return _redirect("/")


@router.post("/week")
def create_week(request: Request, form: Posted) -> RedirectResponse:
    week = text(form, "week_key", _week())
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        if service.get_week_request(week) is not None:
            return _redirect(f"/survey?week={week}")
        profile = service.get_profile()
        if profile is None or not profile.members:
            return _redirect("/setup")
        document = service.new_week_request(week)
        service.save_week_request(document, expected_version=0)
    return _redirect(f"/survey?week={week}")


@router.get("/survey", response_class=HTMLResponse)
def survey(request: Request, week: str | None = None, step: int = 1) -> Response:
    if step not in {1, 2, 3}:
        raise ValueError("Неизвестный шаг создания меню")
    if week:
        week, redirect = _week_or_home(week)
        if redirect is not None:
            return redirect
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        found = service.get_week_request(week) if week else None
        if found is None:
            return _week_start(service, week or _week())
        document, version = found
        ingredients = CatalogService(session).list_ingredients()
        context: dict[str, Any] = {
            "ingredients": ingredients, "ingredient_groups": ingredient_groups(ingredients), "step": step,
            "ingredient_names": {item.id: item.name for item in ingredients},
        }
        document = _with_profile_or_snapshot(service, document)
        context.update(week=week, req=document, version=version)
    return templates.TemplateResponse(request, "survey.html", context)


@router.post("/survey/{week}")
def save_survey(request: Request, week: str, form: Posted) -> Response:
    action = text(form, "action", "save")
    step = integer(form, "step")
    if action not in {"save", "next", "back", "skip", "generate"}:
        raise ValueError("Неизвестное действие создания меню")
    if (action == "generate" and step != 3) or (action == "skip" and step != 2):
        raise ValueError("Действие недоступно на этом шаге")
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        document, version = _request(service, week)
        _version(version, integer(form, "version"))
        document = week_from_form(form, document, CatalogService(session))
        target_week = document.week_key
        if target_week != week:
            if service.get_week_request(target_week) is not None:
                raise HTTPException(409, "Для этого периода уже есть анкета. Откройте её из истории.")
            target = service.new_week_request(target_week)
            document = MenuRequest.model_validate({
                **document.model_dump(), "shopping_date": target.shopping_date, "on_hand": [],
            })
            version = 0
        saved_version = service.save_week_request(document, expected_version=version)
        week = target_week
    if action == "generate":
        return _generate_week(request, week, saved_version)
    next_step = max(1, step - 1) if action == "back" else min(3, step + 1)
    if action == "save":
        next_step = step
    return _redirect(f"/survey?{urlencode({'week': week, 'step': next_step})}")


@router.get("/candidates", response_class=HTMLResponse)
def candidates(request: Request, week: str | None = None) -> Response:
    if week:
        week, redirect = _week_or_home(week)
        if redirect is not None:
            return redirect
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        found = service.get_week_request(week) if week else None
        if found is None:
            return _week_start(service, week or _week())
        document, version = found
        document = _with_profile_or_snapshot(service, document)
        catalog = CatalogService(session)
        recipes = catalog.list_recipes(status="approved")
        ingredients = {item.id: item for item in catalog.list_ingredients()}
        candidates = filter_recipes(recipes, document, ingredients=ingredients)
    reasons: dict[str, int] = {}
    recipes_by_id = {recipe.id: recipe for recipe in recipes}
    composition_blockers: list[dict[str, str]] = []
    for excluded in candidates.excluded:
        code = excluded.reason.split(":")[0]
        reasons[code] = reasons.get(code, 0) + 1
        if code == "composition_unknown":
            ingredient_id = int(excluded.reason.split(":", 1)[1])
            ingredient = ingredients.get(ingredient_id)
            composition_blockers.append({
                "recipe": recipes_by_id[excluded.recipe_id].title_ru,
                "ingredient": ingredient.name if ingredient is not None
                else f"Ингредиент #{ingredient_id} отсутствует в справочнике",
            })
    return templates.TemplateResponse(request, "candidates.html", {
        "week": week, "req": document, "version": version, "cs": candidates, "reasons": reasons,
        "problems": document.validate_for_generation(),
        "composition_blockers": composition_blockers, "ingredients": ingredients,
    })


def _persist_result(service: PlannerService, result: PlanResult, version: int) -> int | None:
    if result.plan is None and result.draft is None:
        return None
    return service.save_draft(result, expected_request_version=version)


def _generate_week(request: Request, week: str, expected_version: int) -> Response:
    with session_scope(_factory(request)) as session:
        document, version = _request(ProfileService(session), week)
        _version(version, expected_version)
        service = PlannerService(session)
        result = service.generate_for_week(week)
        version = int(result.diagnostics.get("request_version", version))
        draft_id = _persist_result(service, result, version)
    log.info("web generate: week=%s status=%s draft=%s", week, result.status, draft_id)
    if draft_id is not None:
        return _redirect(f"/preview?id={draft_id}")
    return templates.TemplateResponse(request, "generate_result.html", {
        "week": week, "req": document, "result": result, "version": version,
    })


@router.post("/generate", response_class=HTMLResponse)
def generate(request: Request, form: Posted) -> Response:
    return _generate_week(request, text(form, "week"), integer(form, "version"))


@router.post("/draft/new")
def manual_draft(request: Request, form: Posted) -> RedirectResponse:
    with session_scope(_factory(request)) as session:
        document, version = _request(ProfileService(session), text(form, "week"))
        _version(version, integer(form, "version"))
        problems = document.validate_for_generation()
        if problems:
            raise ValueError("; ".join(problems))
        draft = MenuDraft(
            request_snapshot=document,
            entries=[
                MenuEntry(day=day, meal=meal, slot_index=slot_index)
                for day in range(document.duration_days)
                for meal, slot_index in document.slot_specs()
            ],
        )
        draft_id = PlannerService(session).save_draft(draft, expected_request_version=version)
    return _redirect(f"/preview?id={draft_id}")


@router.get("/preview", response_class=HTMLResponse)
def preview(request: Request, id: int) -> Response:
    with session_scope(_factory(request)) as session:
        service = PlannerService(session)
        document = service.get_document(id)
        metadata = service.get_metadata(id)
        if metadata["state"] != "draft":
            return _redirect(f"/plan?id={id}")
        _guard_priced_document(document)
        # Черновик, который уже не последний, открывается только для чтения:
        # его ревизия пересчитывалась бы по устаревшей анкете (E2E-06).
        archive = _draft_archive(session, metadata, document)
        if archive is not None:
            result = PlanResult(
                status="invalid_request",
                draft=document if isinstance(document, MenuDraft) else None,
                reasons=[archive["note"]],
            )
            current_version = archive["request_version"]
        else:
            _, current_version = _request(ProfileService(session), document.request_snapshot.week_key)
            if current_version != metadata["request_version"]:
                result = PlanResult(
                    status="invalid_request", draft=document if isinstance(document, MenuDraft) else None,
                    reasons=["Анкета изменилась; этот сохранённый черновик доступен только для чтения."],
                )
            else:
                result = service.get_result(id)
        recipes = CatalogService(session).list_recipes(status="approved")
    return templates.TemplateResponse(request, "generate_result.html", {
        "week": document.request_snapshot.week_key, "result": result, "document": document,
        "plan_id": id, "version": metadata["request_version"], "recipes": recipes,
        "ingredient_names": _snapshot_ingredient_names(document), "current_version": current_version,
        "archive": archive,
    })


@router.post("/confirm-home")
def confirm_home(request: Request, form: Posted) -> RedirectResponse:
    plan_id = integer(form, "plan_id")
    with session_scope(_factory(request)) as session:
        service = PlannerService(session)
        _draft_version(service, plan_id, integer(form, "version"))
        result = service.confirm_draft_home(plan_id)
        version = int(result.diagnostics["request_version"])
        draft_id = _persist_result(service, result, version)
        if draft_id is None:
            raise ValueError("; ".join(result.reasons))
    return _redirect(f"/preview?id={draft_id}")


@router.post("/accept")
def accept(request: Request, form: Posted) -> RedirectResponse:
    with session_scope(_factory(request)) as session:
        service = PlannerService(session)
        plan_id = integer(form, "plan_id")
        version = integer(form, "version")
        _draft_version(service, plan_id, version)
        _guard_priced_document(service.get_document(plan_id))
        result = service.get_result(plan_id)
        if result.status != "ready":
            raise HTTPException(
                409, "Принять можно только готовое проверенное меню: " + "; ".join(result.reasons),
            )
        accepted_id = service.save_plan(result, expected_request_version=version)
    return _redirect(f"/plan?id={accepted_id}")


def _snapshot_ingredient_names(document: MenuPlan | MenuDraft) -> dict[int, str]:
    return {
        ingredient.id: ingredient.name
        for snapshot in document.recipe_snapshots for ingredient in snapshot.ingredients.values()
    }


# Порядок и подписи состояний ревизии плана (E2E-06).
_STATE_LABELS = {"draft": "Черновик", "accepted": "Принятое меню", "superseded": "Заменено"}


def _history(
    session: Session, week: str | None, *, active_id: int | None = None, newest_id: int | None = None,
) -> list[dict[str, Any]]:
    """Ревизии периода с подсказкой, какая из них откроется (E2E-06).

    Ссылки ведут только туда, где ревизия действительно откроется: активный
    план, свежий черновик и архивный план — режим только-чтение. Остальные
    ревизии показываем текстом («Черновик устарел»), чтобы не было 409.
    """
    if week is None:
        return []
    meta = session.execute(
        select(PlanRow.id, PlanRow.revision, PlanRow.state).join(WeekRequestRow)
        .where(WeekRequestRow.week_key == week).order_by(PlanRow.revision.desc()),
    ).all()
    newest_draft = next((row.id for row in meta if row.state == "draft"), None)
    records: list[dict[str, Any]] = []
    for row in meta:
        label = _STATE_LABELS.get(row.state, row.state)
        href: str | None = None
        if row.state == "draft":
            if row.id == newest_draft:
                href, label = f"/preview?id={row.id}", "Черновик"
            else:
                label = "Черновик устарел"
        elif row.id == active_id:
            label = "Принятое меню · открыто"
        elif row.id == newest_id:
            href = f"/plan?id={row.id}"
        records.append({"id": row.id, "revision": row.revision, "state": row.state,
                        "label": label, "href": href})
    return records


def _plan_context(
    session: Session, week: str | None, plan_id: int | None, *, read_only: bool = False,
) -> dict[str, Any]:
    service = PlannerService(session)
    if plan_id is None:
        row = session.scalar(select(PlanRow).join(WeekRequestRow).where(
            WeekRequestRow.week_key == week, PlanRow.is_active == 1,
        ))
        if row is None:
            raise HTTPException(404, "Нет принятого меню")
        plan_id = row.id
    document = service.get_document(plan_id)
    if not isinstance(document, MenuPlan):
        raise HTTPException(409, "Это черновик; откройте предпросмотр")
    week = document.week_key
    active = session.scalar(select(PlanRow).join(WeekRequestRow).where(
        WeekRequestRow.week_key == week, PlanRow.is_active == 1,
    ))
    history = _history(session, week, active_id=active.id if active is not None else None,
                       newest_id=plan_id)
    shopping_list = shopping_list_for(document)
    return {
        "plan": document, "quote": document.basket_quote, "week": week, "plan_id": plan_id,
        "version": service.get_metadata(plan_id)["request_version"], "history": history,
        "read_only": read_only,
        "checks": service.shopping_checks(plan_id),
        "ingredient_names": _snapshot_ingredient_names(document),
        "shopping_list": shopping_list,
        "department_order": list(dict.fromkeys(
            item.department for item in (
                document.basket_quote.items if document.basket_quote is not None else shopping_list.items
            )
        )),
        "observations": {
            item.idempotency_key: item for item in document.price_snapshot.observations
        } if document.price_snapshot is not None else {},
    }


def _archive_note(replaced: PlanRow, active: PlanRow | None, when: datetime | None) -> str:
    """Плашка архивной ревизии: «Заменено ревизией N от <дата>» (E2E-06)."""
    if active is None or active.revision <= replaced.revision:
        return "Архивная ревизия"
    if when is None:
        return f"Заменено ревизией {active.revision}"
    return f"Заменено ревизией {active.revision} от {russian_date(when)}"


def _draft_archive(
    session: Session, metadata: dict[str, int | str], document: MenuPlan | MenuDraft,
) -> dict[str, Any] | None:
    """Признак устаревшего черновика для режима только-чтение или None (E2E-06)."""
    week = document.request_snapshot.week_key
    rows = session.execute(
        select(PlanRow.id, PlanRow.revision, PlanRow.state, PlanRow.created_at, PlanRow.is_active)
        .join(WeekRequestRow).where(WeekRequestRow.week_key == week)
        .order_by(PlanRow.revision.desc()),
    ).all()
    plan_id = metadata["plan_id"]
    later = [row for row in rows if row.id != plan_id and row.revision > metadata["revision"]]
    active = next((row for row in rows if row.is_active == 1), None)
    # Черновик устарел, если его перекрывает более новая ревизия — как в
    # PlannerService.get_result: активный план старшей ревизии уже не пересчитать.
    superseded = active is not None and metadata["revision"] <= active.revision
    if not later and not superseded:
        return None
    superseder = later[0] if later else None
    why = "Черновик устарел: анкета или меню уже пересчитывались"
    if superseder is not None:
        superseder_label = _STATE_LABELS.get(superseder.state, superseder.state)
        why += f" (следующая ревизия №{superseder.revision}: {superseder_label})"
    if active is not None:
        why += f". Сейчас принято меню ревизии {active.revision}"
    return {
        "note": why + "; этот черновик доступен только для чтения.",
        "request_version": int(metadata["request_version"]),
        "revision": int(metadata["revision"]),
        "superseder_revision": superseder.revision if superseder is not None else None,
        "superseder_date": _moscow_datetime(superseder.created_at) if superseder is not None else None,
    }


def _plan_page_context(
    session: Session, week: str, plan_id: int | None,
) -> dict[str, Any] | RedirectResponse:
    if plan_id is not None:
        row = session.get(PlanRow, plan_id)
        if row is None:
            raise LookupError("Меню не найдено")
        if row.state == "draft":
            return _redirect(f"/preview?id={plan_id}")
        # Устаревшая ревизия открывается только для чтения; 409 не бросаем (E2E-06).
        active = session.scalar(select(PlanRow).where(
            PlanRow.week_request_id == row.week_request_id, PlanRow.is_active == 1,
        ))
        plan_week = session.scalar(
            select(WeekRequestRow.week_key).where(WeekRequestRow.id == row.week_request_id),
        )
        read_only = active is None or active.id != plan_id
        context = _plan_context(session, plan_week or week, plan_id, read_only=read_only)
        context["archive_note"] = (
            _archive_note(row, active, _moscow_datetime(row.created_at)) if read_only else None
        )
        return context
    active = session.scalar(select(PlanRow).join(WeekRequestRow).where(
        WeekRequestRow.week_key == week, PlanRow.is_active == 1,
    ))
    if active is not None:
        return _plan_context(session, week, active.id)
    service = ProfileService(session)
    found = service.get_week_request(week)
    if found is None:
        return _week_start(service, week)
    _, version = found
    draft_id = session.scalar(select(PlanRow.id).join(WeekRequestRow).where(
        WeekRequestRow.week_key == week, PlanRow.state == "draft", PlanRow.request_version == version,
    ).order_by(PlanRow.revision.desc()).limit(1))
    if draft_id is not None:
        return _redirect(f"/preview?id={draft_id}")
    return _redirect(f"/survey?week={week}")


@router.get("/plan", response_class=HTMLResponse)
def plan_view(request: Request, week: str | None = None, id: int | None = None) -> Response:
    week, redirect = _week_or_home(week)
    if redirect is not None:
        return redirect
    with session_scope(_factory(request)) as session:
        context = _plan_page_context(session, week, id)
        if isinstance(context, RedirectResponse):
            return context
        context["recipes"] = CatalogService(session).list_recipes(status="approved")
    return templates.TemplateResponse(request, "plan.html", context)


@router.post("/replace")
def replace(request: Request, form: Posted) -> RedirectResponse:
    with session_scope(_factory(request)) as session:
        service = PlannerService(session)
        plan_id = integer(form, "plan_id")
        _version(int(service.get_metadata(plan_id)["request_version"]), integer(form, "version"))
        document = service.get_document(plan_id)
        day = integer(form, "day")
        meal_name, separator, index_text = text(form, "meal").partition(":")
        try:
            slot_index = int(index_text) if separator else 0
        except ValueError:
            raise BadInputError("Неизвестный приём пищи") from None
        specs = document.request_snapshot.slot_specs()
        if (meal_name, slot_index) not in specs:
            raise BadInputError("Неизвестный приём пищи")
        meal = cast(Meal, meal_name)
        recipe_id = integer(form, "recipe_id")
        original = next(
            (
                entry for entry in document.entries
                if entry.day == day and entry.meal == meal and entry.slot_index == slot_index
            ),
            None,
        )
        # Порции слота — только ориентир; правила нового блюда применяет сервис.
        original_servings = {
            portion.member_id: portion.servings for portion in (original.portions or [])
        } if original is not None else {}
        servings: dict[str, Decimal] = {}
        explicit: set[str] = set()
        for member in document.request_snapshot.members:
            value = text(form, f"servings_{member.id}")
            if value:
                try:
                    parsed = Decimal(value.replace(",", ".").strip())
                except ArithmeticError as exc:
                    raise BadInputError(
                        f"Порция для {member.label} указана не числом; укажите число."
                    ) from exc
                if parsed <= 0:
                    raise BadInputError(f"Порция для {member.label} должна быть больше нуля.")
                servings[member.id] = parsed
                explicit.add(member.id)
            elif member.id in original_servings:
                servings[member.id] = original_servings[member.id]
            else:
                raise BadInputError(
                    f"Укажите порцию для {member.label}: исходное блюдо ещё не заполнено."
                )
        result = service.replace_entry(
            plan_id, day, meal, recipe_id, servings, frozenset(explicit), slot_index=slot_index,
        )
        draft_id = _persist_result(service, result, integer(form, "version"))
        if draft_id is None:
            reason = "; ".join(result.reasons) or "Не удалось применить замену; выберите другое блюдо."
            raise BadInputError(reason)
    return _redirect(f"/preview?id={draft_id}")


@router.get("/shopping", response_class=HTMLResponse)
def shopping(request: Request, week: str | None = None, id: int | None = None) -> Response:
    week, redirect = _week_or_home(week)
    if redirect is not None:
        return redirect
    with session_scope(_factory(request)) as session:
        context = _plan_page_context(session, week, id)
        if isinstance(context, RedirectResponse):
            return context
    return templates.TemplateResponse(request, "shopping.html", context)


@router.post("/shopping/check")
def shopping_check(request: Request, form: Posted) -> RedirectResponse:
    plan_id = integer(form, "plan_id")
    with session_scope(_factory(request)) as session:
        service = PlannerService(session)
        ingredient_id = integer(form, "ingredient_id")
        checks = service.shopping_checks(plan_id)
        if checks.get(ingredient_id, False) != (text(form, "previous") == "1"):
            raise HTTPException(409, "Галочка уже изменена; обновите список")
        service.set_shopping_check(plan_id, ingredient_id, text(form, "bought") == "on")
    return _redirect(f"/shopping?id={plan_id}")


@router.get("/pdf")
def pdf(request: Request, week: str | None = None, id: int | None = None) -> FileResponse:
    from app.services.report import render_pdf

    with session_scope(_factory(request)) as session:
        context = _plan_context(session, week, id)
    plan = context["plan"]
    target = load_settings().path("out_dir") / f"week-{plan.week_key}-r{plan.revision}.pdf"
    render_pdf(plan, target)
    return FileResponse(target, media_type="application/pdf", filename=target.name)


@router.get("/shopping/pdf")
def shopping_pdf(request: Request, week: str | None = None, id: int | None = None) -> FileResponse:
    """PDF списка покупок (E2E-12): отдельный файл, не меню."""
    from app.services.report import render_shopping_pdf

    week, redirect = _week_or_home(week)
    if redirect is not None:
        return redirect  # type: ignore[return-value]
    with session_scope(_factory(request)) as session:
        context = _plan_page_context(session, week, id)
        if isinstance(context, RedirectResponse):
            return context  # type: ignore[return-value]
        plan = context["plan"]
        if not isinstance(plan, MenuPlan):
            raise HTTPException(409, "Это черновик; скачать список покупок можно только для принятого меню")
        checks = context["checks"]
        target = load_settings().path("out_dir") / f"week-{plan.week_key}-r{plan.revision}-shopping.pdf"
        render_shopping_pdf(plan, target, checks)
    return FileResponse(target, media_type="application/pdf", filename=target.name)



@router.get("/catalog", response_class=HTMLResponse)
def catalog(request: Request) -> HTMLResponse:
    with session_scope(_factory(request)) as session:
        service = CatalogService(session)
        records = {
            "ingredient": service.list_ingredients(), "recipe": service.list_recipes(),
            "tool": service.list_tools(),
        }
    examples = {
        "ingredient": Ingredient(id=0, name="Морковь", unit="g", department="овощи-фрукты"),
        "recipe": Recipe(id=0, revision=1, status="needs_review", title_ru="Морковь с чесноком",
                         source=SourceRef(name="manual", source_id="manual-example-1"),
                         nutrition=RecipeNutrition(
                             per_portion=Nutrients(kcal=Decimal("120")),
                             precision="manual",
                         )),
        "tool": Tool(id="grill_pan", name="Сковорода-гриль", kind="utensil"),
    }
    return templates.TemplateResponse(request, "catalog.html", {"records": records, "examples": examples})


@router.get("/recipe-image/{recipe_id}")
def recipe_image(request: Request, recipe_id: int) -> FileResponse:
    """Фото рецепта из локальной копии; путь обязан лежать внутри vkusvill_dir/images.

    Сборщик пишет `local_path` относительно `vkusvill_dir` (`images/<slug>.jpg`),
    поэтому относительные пути разрешаются от него, а не от текущего каталога;
    абсолютные пути принимаются только если они уже внутри `images/`.
    """
    with session_scope(_factory(request)) as session:
        recipe = CatalogService(session).get_recipe(recipe_id)
        image = recipe.image
    if image is None or not image.local_path:
        raise HTTPException(404, "У рецепта нет фото")
    vkusvill_dir = load_settings().path("vkusvill_dir")
    images_dir = (vkusvill_dir / "images").resolve()
    stored = Path(image.local_path)
    path = (stored if stored.is_absolute() else vkusvill_dir / stored).resolve()
    if not path.is_relative_to(images_dir) or not path.is_file():
        raise HTTPException(404, "Файл фото не найден")
    media_type = {
        ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
    }.get(path.suffix.casefold(), "image/jpeg")
    return FileResponse(path, media_type=media_type,
                        headers={"Cache-Control": "private, max-age=86400"})


@router.post("/catalog/seed-tools")
def seed_tools(request: Request, form: Posted) -> RedirectResponse:
    with session_scope(_factory(request)) as session:
        seed(session)
    return _redirect("/catalog")


@router.post("/catalog/{kind}")
def save_catalog(request: Request, kind: str, form: Posted) -> RedirectResponse:
    with session_scope(_factory(request)) as session:
        service = CatalogService(session)
        raw = text(form, "document")
        expected = text(form, "expected")
        if kind == "ingredient":
            ingredient = Ingredient.model_validate_json(raw)
            if expected:
                current = next(
                    (item for item in service.list_ingredients() if item.id == ingredient.id), None,
                )
                if current is None or fingerprint(current.model_dump_json()) != expected:
                    raise HTTPException(409, "Ингредиент изменён; обновите страницу")
                service.update_ingredient(ingredient)
            else:
                service.add_ingredient(ingredient)
        elif kind == "recipe":
            if text(form, "editor") == "simple":
                current_recipe = (
                    service.get_recipe(integer(form, "recipe_id")) if expected else None
                )
                if current_recipe is not None and fingerprint(current_recipe.model_dump_json()) != expected:
                    raise HTTPException(409, "Карточка изменена; обновите страницу")
                recipe = recipe_from_form(form, current_recipe)
            else:
                recipe = Recipe.model_validate_json(raw)
            if expected:
                current_recipe = service.get_recipe(recipe.id)
                if fingerprint(current_recipe.model_dump_json()) != expected:
                    raise HTTPException(409, "Карточка изменена; обновите страницу")
                if (recipe.source.name, recipe.source.source_id) != (
                    current_recipe.source.name, current_recipe.source.source_id,
                ):
                    raise ValueError("Идентичность источника существующей карточки изменять нельзя")
                service.update_recipe(recipe)
            else:
                recipe = service.add_recipe(recipe)
            if text(form, "action") == "approve":
                service.approve_recipe(recipe.id)
        elif kind == "tool":
            service.add_tool(Tool.model_validate_json(raw))
        else:
            raise HTTPException(404, "Неизвестный тип документа")
    return _redirect("/catalog")


@router.get("/stores", response_class=HTMLResponse)
def stores(request: Request, week: str = "") -> HTMLResponse:
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        document = service.get_profile() or FamilyProfile()
        version = service.get_profile_version() or 0
        available = _stores(session)
    example = StoreContext(id=0, chain="lenta", external_store_id="", address="", channel="lo",
                           resolution_source="manual", resolved_at=datetime.now(UTC))
    return templates.TemplateResponse(request, "stores.html", {
        "stores": available, "profile": document, "week": week, "version": version, "example": example,
    })


async def _find_stores(location: LocationQuery) -> list[StoreContext]:
    settings = load_settings()
    async with LentaMcpClient(endpoint=str(settings.get("lenta_mcp_url"))) as client:
        await client.initialize()
        return await LentaPriceSource(client).resolve_stores(location)


@router.post("/stores/find")
def find_stores(request: Request, form: Posted) -> RedirectResponse:
    location = LocationQuery.model_validate({
        "address": text(form, "address") or None,
        "coordinates": {"latitude": text(form, "latitude"), "longitude": text(form, "longitude")}
        if text(form, "latitude") or text(form, "longitude") else None,
    })
    try:
        found = asyncio.run(_find_stores(location))
    except LentaMcpError as exc:
        raise HTTPException(502, f"Поиск недоступен: {exc}. Доступен ручной ввод точки.") from exc
    with session_scope(_factory(request)) as session:
        for store in found:
            PricesService(session).save_store(store)
    return _redirect(f"/stores?week={text(form, 'week')}")


@router.post("/stores/manual")
def manual_store(request: Request, form: Posted) -> RedirectResponse:
    store = StoreContext.model_validate_json(text(form, "document"))
    if store.resolution_source != "manual":
        raise ValueError("Для ручного ввода укажите resolution_source=manual")
    with session_scope(_factory(request)) as session:
        if any((item.chain, item.external_store_id, item.channel) ==
               (store.chain, store.external_store_id, store.channel) for item in _stores(session)):
            raise HTTPException(409, "Точка уже существует; выберите её, не перезаписывая данные")
        PricesService(session).save_store(store)
    return _redirect(f"/stores?week={text(form, 'week')}")


@router.post("/stores/select")
def select_store(request: Request, form: Posted) -> RedirectResponse:
    week = text(form, "week")
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        store = PricesService(session).get_store(integer(form, "store_id"))
        version = service.get_profile_version() or 0
        _version(version, integer(form, "version"))
        profile = service.get_profile() or FamilyProfile()
        service.save_profile(
            FamilyProfile.model_validate({**profile.model_dump(), "store_id": store.id}),
            expected_version=version,
        )
    return _redirect(f"/survey?week={week}" if week else "/setup")


@router.get("/prices", response_class=HTMLResponse)
def prices(request: Request, store_id: int | None = None) -> HTMLResponse:
    with session_scope(_factory(request)) as session:
        available = _stores(session)
        service = PricesService(session)
        store = service.get_store(store_id) if store_id is not None else None
        observations = [
            PriceObservation.model_validate_json(row.document_json)
            for row in session.scalars(select(PriceObservationRow).where(
                PriceObservationRow.store_id == store_id,
            ).order_by(PriceObservationRow.id.desc()))
        ] if store_id is not None else []
        context: dict[str, Any] = {
            "stores": available, "store": store, "observations": observations,
            "ingredients": CatalogService(session).list_ingredients(),
            "mappings": service.confirmed_mappings(store_id) if store_id is not None else [],
            "automatic_refresh": request.app.state.settings.get("automatic_price_refresh"),
            "product": {
                "schema_version": 1, "sku": "", "name": "", "unit": "g", "sale_kind": "pack",
                "pack_qty": None, "price_basis_qty": None, "min_qty": None, "step_qty": None,
                "composition": None, "attributes": {}, "composition_reviewed": False,
                "allergens": [], "diet_tags": [],
            },
        }
    return templates.TemplateResponse(request, "prices.html", context)


@router.post("/prices/manual")
def manual_price(request: Request, form: Posted) -> RedirectResponse:
    product = StoreProduct.model_validate_json(text(form, "product"))
    store_id = integer(form, "store_id")
    with session_scope(_factory(request)) as session:
        service = PricesService(session)
        service.get_store(store_id)
        service.set_manual_price(
            store_id, product.sku, integer(form, "price_kopecks"),
            date.fromisoformat(text(form, "valid_until")) if text(form, "valid_until") else None,
            loyalty_applicable=text(form, "loyalty_applicable") == "on",
            conditions=text(form, "conditions") or None, product_snapshot=product,
        )
        if text(form, "ingredient_id"):
            ingredient_id = integer(form, "ingredient_id")
            if ingredient_id not in {item.id for item in CatalogService(session).list_ingredients()}:
                raise ValueError("Ингредиент не найден")
            service.propose_mapping(ingredient_id, store_id, product.sku)
            if text(form, "confirm_mapping") == "on":
                service.confirm_mapping(ingredient_id, store_id, product.sku)
    return _redirect(f"/prices?store_id={store_id}")


@router.get("/recipes", response_class=HTMLResponse)
def recipes_page(request: Request) -> HTMLResponse:
    """Список утверждённых рецептов карточками с фото, описанием и тегами."""
    with session_scope(_factory(request)) as session:
        recipes = CatalogService(session).list_recipes(status="approved")
        ingredients = CatalogService(session).list_ingredients()
    return templates.TemplateResponse(request, "recipes.html", {
        "recipes": recipes, "ingredient_names": {item.id: item.name for item in ingredients},
    })


@router.get("/recipes/{recipe_id}", response_class=HTMLResponse)
def recipe_page(request: Request, recipe_id: int) -> HTMLResponse:
    """Полная карточка рецепта: фото, КБЖУ, ингредиенты, шаги и источник."""
    with session_scope(_factory(request)) as session:
        catalog = CatalogService(session)
        try:
            recipe = catalog.get_recipe(recipe_id)
        except LookupError as exc:
            raise HTTPException(404, "Рецепт не найден") from exc
        ingredients = catalog.list_ingredients()
    return templates.TemplateResponse(request, "recipe_page.html", {
        "recipe": recipe, "ingredient_names": {item.id: item.name for item in ingredients},
    })

