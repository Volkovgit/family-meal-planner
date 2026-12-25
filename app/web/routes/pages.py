"""Локальный процесс: профиль → анкета → сохранённый черновик → меню → закупка.

Страницы серверные (Jinja2 + HTMX). Все данные — через сервисы ядра,
те же функции доступны из CLI.
"""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import FormData, UploadFile

from app.config import load_settings
from app.db.models import PlanRow, PriceObservationRow, StoreRow, WeekRequestRow
from app.db.session import session_scope
from app.errors import BadInputError, FieldError
from app.log import get_logger
from app.services.allergens import label as allergen_label
from app.services.contracts import (
    ALL_MEALS,
    SNACK_MEAL,
    CandidateSet,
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
    OnHandItem,
    PlanResult,
    PriceObservation,
    Recipe,
    RecipeNutrition,
    ShoppingList,
    SourceRef,
    StoreContext,
    StoreProduct,
    Tool,
    Unit,
)
from app.services.diets import DIET_CODES, diet_label, parse_diet
from app.services.feedback import FeedbackService
from app.services.planner.affordability import estimate_cost
from app.services.planner.filtering import filter_recipes
from app.services.planner.portions import portions_hint
from app.services.planner.search import (
    ECONOMY_WARNING,
    _meal_shortages,
    exclusion_label,
)
from app.services.planner.service import PlannerService
from app.services.prices.lenta_mcp import LentaMcpClient, LentaMcpError, LentaPriceSource
from app.services.prices.service import PricesService
from app.services.profile.service import ProfileService
from app.services.recipes.seed_tools import SEED_TOOL_PRESETS, seed
from app.services.recipes.service import (
    RECIPE_SORT_LABELS,
    RECIPE_SORTS,
    CatalogService,
    RecipeFilter,
    RecipeSort,
)
from app.services.recipes.tags import KNOWN_TAGS, normalize_tag, tag_label
from app.services.shopping.requirements import (
    build_shopping_list,
    ingredient_needs,
    shopping_list_for,
    unit_label,
)
from app.text import (
    department_label,
    department_rank,
    products_word,
    quantity,
    shop_quantity,
)
from app.web.forms import (
    integer,
    member_label_errors,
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
        for name in ("forms.js", "feedback.js", "recipes.js", "styles.css")
    }


templates.env.filters["money"] = money
templates.env.filters["moscow_time"] = moscow_time
templates.env.filters["quantity"] = quantity
templates.env.filters["shop_quantity"] = shop_quantity
templates.env.filters["department_label"] = department_label
templates.env.filters["plural_ru"] = plural_ru
templates.env.filters["days_word"] = days_word
templates.env.filters["portions_word"] = portions_word
templates.env.filters["russian_date"] = russian_date
# Те же форматтеры доступны как функции: часть шаблонов вызывает их напрямую.
templates.env.globals.update(
    quantity=quantity, shop_quantity=shop_quantity, department_label=department_label,
    plural_ru=plural_ru, days_word=days_word, portions_word=portions_word,
    products_word=products_word,
)
templates.env.globals["fingerprint"] = fingerprint
templates.env.globals["asset_url"] = _asset_urls(Path(__file__).parent.parent / "static").__getitem__
templates.env.globals["menu_period"] = MenuPeriod.from_key
templates.env.globals["tag_label"] = tag_label
# Подписи аллергенов и диеты для карточек рецептов (P0-05/P1-05).
templates.env.globals["allergen_label"] = allergen_label
templates.env.globals["diet_label"] = diet_label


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
def setup(request: Request, saved: str | None = None) -> HTMLResponse:
    """Настройки семьи; `?saved=1` — плашка «Семья сохранена» после редиректа (P1-11).

    Подтверждение передаётся только строкой запроса, без сессии и cookie.
    """
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        context = _form_context(session)
        context.update(profile=service.get_profile() or FamilyProfile(),
                       version=service.get_profile_version() or 0)
    context.update(error_fields={}, field_error="", saved=saved == "1")
    return templates.TemplateResponse(request, "setup.html", context)


def _empty_setup_values() -> dict[str, Any]:
    """Пустая форма `/setup`, если `FieldError` пришёл без сохранённых значений."""
    return {
        "members": [{"id": "", "label": "", "kcal": ""}],
        "restrictions_answer": "",
        "tools_answer": "",
        "available_tool_ids": [],
        "excluded_ingredient_ids": [],
        "dislikes": [],
        "allergen_exclusions": "",
        "diet": "",
        "no_repeat_days": "",
        "address": "",
        "latitude": "",
        "longitude": "",
    }


def _setup_form_values(form: FormData) -> dict[str, Any]:
    """Сырые значения `/setup` для перерисовки формы при ошибке (P0-04).

    Сохраняются все поля, в т.ч. отмеченные продукты и инструменты: пользователь
    не заполняет заново 200+ чекбоксов.
    """
    def int_list(name: str) -> list[int]:
        result: list[int] = []
        for value in form.getlist(name):
            try:
                result.append(int(str(value)))
            except (TypeError, ValueError):
                continue
        return result

    members: list[dict[str, str]] = []
    ids = [str(value).strip() for value in form.getlist("member_id")]
    labels = [str(value).strip() for value in form.getlist("member_label")]
    kcals = [str(value).strip() for value in form.getlist("member_kcal")]
    for index in range(max(len(ids), len(labels), len(kcals))):
        members.append({
            "id": ids[index] if index < len(ids) else "",
            "label": labels[index] if index < len(labels) else "",
            "kcal": kcals[index] if index < len(kcals) else "",
        })
    if not members:
        members = [{"id": "", "label": "", "kcal": ""}]
    return {
        "members": members,
        "restrictions_answer": text(form, "restrictions_answer"),
        "tools_answer": text(form, "tools_answer"),
        "available_tool_ids": [str(value) for value in form.getlist("available_tool_ids")],
        "excluded_ingredient_ids": int_list("excluded_ingredient_ids"),
        "dislikes": int_list("dislikes"),
        "allergen_exclusions": text(form, "allergen_exclusions"),
        "diet": text(form, "diet"),
        "no_repeat_days": text(form, "no_repeat_days"),
        "address": text(form, "address"),
        "latitude": text(form, "latitude"),
        "longitude": text(form, "longitude"),
    }


def _entered_profile(values: dict[str, Any], version: int, member_errors: list[str | None]) -> dict[str, Any]:
    """Представление введённого для `profile_fields.html` (те же имена, что у `profile`)."""
    members = values.get("members") or [{"id": "", "label": "", "kcal": ""}]
    return {
        "members": [
            {
                "id": member.get("id", ""),
                "label": member.get("label", ""),
                "kcal_target": member.get("kcal", ""),
                "error": member_errors[index] if index < len(member_errors) else None,
            }
            for index, member in enumerate(members)
        ],
        "restrictions_answer": values.get("restrictions_answer", ""),
        "restrictions_answered": values.get("restrictions_answer") in {"none", "specified"},
        "tools_answer": values.get("tools_answer", ""),
        "tools_answered": values.get("tools_answer") in {"none", "specified"},
        "available_tool_ids": values.get("available_tool_ids", []),
        "excluded_ingredient_ids": values.get("excluded_ingredient_ids", []),
        "dislikes": values.get("dislikes", []),
        "allergen_exclusions": values.get("allergen_exclusions", ""),
        "diet": values.get("diet", ""),
        "has_restrictions": bool(
            values.get("allergen_exclusions")
            or values.get("excluded_ingredient_ids")
            or values.get("dislikes")
            or values.get("diet")
        ),
        "no_repeat_days": values.get("no_repeat_days", ""),
        "address": values.get("address", ""),
        "latitude": values.get("latitude", ""),
        "longitude": values.get("longitude", ""),
        "version": version,
    }


def _render_setup_error(
    request: Request, form: FormData, error: FieldError, version: int,
    values: dict[str, Any] | None = None,
) -> HTMLResponse:
    """Перерисовать `/setup` с введёнными значениями и ошибкой у поля (HTTP 400)."""
    entered = dict(values) if values is not None else _setup_form_values(form)
    if not entered.get("members"):
        entered = {**_empty_setup_values(), **entered}
    with session_scope(_factory(request)) as session:
        context = _form_context(session)
    error_fields = dict(error.field_errors or ({error.field: error.user_message} if error.field else {}))
    member_errors = member_label_errors(form)
    context.update(
        profile=_entered_profile(entered, version, member_errors or []),
        version=version,
        error_fields=error_fields,
        field_error=error.user_message,
        saved=False,
    )
    log.info("web setup: ошибка формы %s — %s", error.field, error.user_message)
    return templates.TemplateResponse(request, "setup.html", context, status_code=400)


@router.post("/setup")
def save_setup(request: Request, form: Posted) -> Response:
    """Сохранить настройки семьи; при ошибке — перерисовать форму с введённым (P0-04)."""
    with session_scope(_factory(request)) as session:
        service = ProfileService(session)
        try:
            version = integer(form, "version")
        except ValueError as exc:
            raise HTTPException(400, "Не удалось определить версию настроек. Обновите страницу.") from exc
        _version(service.get_profile_version(), version)
        try:
            profile = profile_from_form(
                form, service.get_profile() or FamilyProfile(), CatalogService(session),
            )
        except FieldError as exc:
            saved = exc.values if exc.values else None
            return _render_setup_error(request, form, exc, version, saved)
        except ValidationError as exc:
            field = str(exc.errors()[0].get("loc", ["members"])[0]) if exc.errors() else "members"
            error = FieldError("Проверьте введённые данные", field=field, anchor=field)
            return _render_setup_error(request, form, error, version)
        service.save_profile(profile, expected_version=version)
    # P1-11: остаёмся в настройках с подтверждением «Семья сохранена»; отсюда
    # явная кнопка «Составить меню» ведёт на /start (анкета предзаполняется из профиля).
    return _redirect("/setup?saved=1")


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


def _candidates_recommendations(
    document: MenuRequest, candidates: CandidateSet, reasons: dict[str, int],
) -> dict[str, Any]:
    """Конкретные рекомендации для `/candidates`, когда меню не собрать (P1-05).

    Показывает:
    - `shortages`: по каким ролям приёмов не хватает рецептов при окне
      повторов (`доступно`/`нужно`, сколько дней закрывает текущий набор);
    - `hints`: человеческие действия со ссылками (уменьшить окно повторов до 2,
      добавить технику, снять отдельные исключения, изменить анкету);
    - `can_reduce_window`: можно ли предложить уменьшение окна (оно больше 2).
    """
    shortages = _meal_shortages(document, candidates)
    hints: list[dict[str, str]] = []
    if shortages:
        current_window = document.no_repeat_days
        if current_window > 2:
            hints.append({
                "text": (
                    f"Уменьшить окно повторов с {current_window} до 2 дн. — тогда за 2 дня "
                    f"понадобится в два раза меньше разных блюд на приём."
                ),
                "href": "/setup#repeat-preferences",
                "label": "Повторы блюд",
            })
        hints.append({
            "text": "Добавить подходящие рецепты или проверить, какая техника отмечена в анкете.",
            "href": "/setup#kitchen-tools",
            "label": "Настроить технику/продукты",
        })
        hints.append({
            "text": "Снять отдельные исключения продуктов в настройках семьи или анкете периода.",
            "href": f"/survey?week={document.week_key}&amp;step=1",
            "label": "Изменить анкету",
        })
    elif reasons.get("tool_missing"):
        hints.append({
            "text": "Отметить недостающую кухонную технику в настройках семьи.",
            "href": "/setup#kitchen-tools",
            "label": "Настроить технику/продукты",
        })
    if reasons.get("diet"):
        hints.append({
            "text": (
                "Проверить диету: фильтр понимает «вегетарианская», «веганская», "
                "«без глютена», «без молочного». Диета по дням не поддерживается — "
                "выберите общую диету или исключите продукты."
            ),
            "href": "/setup#restrictions",
            "label": "Ограничения и диета",
        })
    if reasons.get("excluded_ingredient") or reasons.get("allergen") or reasons.get("composition_unknown"):
        hints.append({
            "text": (
                "Проверить исключённые продукты и аллергены: возможно, продукт исключён "
                "шире, чем нужно, или у ингредиента не подтверждён состав."
            ),
            "href": "/setup#restrictions",
            "label": "Ограничения и диета",
        })
    return {
        "shortages": [
            {
                "meal": item.meal,
                "label": item.label,
                "available": item.available,
                "needed": item.needed,
                "slots_per_day": item.slots_per_day,
                "days_covered": item.days_covered,
            }
            for item in shortages
        ],
        "shortage_hints": hints,
        "can_reduce_window": bool(shortages) and document.no_repeat_days > 2,
    }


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
    # P1-05: диета — честное предупреждение (по дням не поддерживается, неизвестная
    # строка не распознана), плюс рекомендации по нехватке рецептов.
    diet_notice = parse_diet(document.diet).warning()
    recommendations = _candidates_recommendations(document, candidates, reasons)
    return templates.TemplateResponse(request, "candidates.html", {
        "week": week, "req": document, "version": version, "cs": candidates, "reasons": reasons,
        "problems": document.validate_for_generation(),
        "composition_blockers": composition_blockers, "ingredients": ingredients,
        "diet_notice": diet_notice,
        "reason_labels": {code: exclusion_label(code) for code in reasons},
        **recommendations,
    })


_REPLACE_EXCLUSION_LABELS: dict[str, str] = {
    "allergen": "аллергены",
    "excluded_ingredient": "исключённые продукты",
    "diet": "диета",
    "disliked": "нелюбимые блюда",
    "tool_missing": "нет техники",
    "composition_unknown": "непроверенный состав",
    "incomplete": "неполные карточки",
    "budget_tier": "режим «эконом»",
    "meal_mismatch": "другой приём",
    "not_approved": "не утверждены",
    "demo_recipe": "демо-карточки",
}


def _replace_context(session: Session, document: MenuPlan | MenuDraft) -> dict[str, Any]:
    """Рецепты для формы замены только из разрешённых семье (P0-02).

    Тот же фильтр, что у подбора меню: аллергены, исключённые продукты,
    диета, «не люблю», техника, статус. Запрещённые блюда в список не
    попадают; в форме остаётся сводка причин без названий.
    """
    request = document.request_snapshot
    catalog = CatalogService(session)
    approved = catalog.list_recipes(status="approved")
    ingredients = {item.id: item for item in catalog.list_ingredients()}
    candidates = filter_recipes(approved, request, ingredients=ingredients)
    allowed_meals: dict[int, list[Meal]] = {}
    for meal, recipes in candidates.by_meal.items():
        for recipe in recipes:
            allowed_meals.setdefault(recipe.id, []).append(meal)
    slot_roles = list(request.slot_roles)
    options: list[dict[str, Any]] = []
    for recipe in approved:
        meals = [meal for meal in slot_roles if meal in allowed_meals.get(recipe.id, [])]
        if not meals:
            continue
        options.append({
            "recipe": recipe, "meals": meals, "hint": portions_hint(recipe),
        })
    counts: dict[str, int] = {}
    for excluded in candidates.excluded:
        code = excluded.reason.split(":", 1)[0]
        counts[code] = counts.get(code, 0) + 1
    hidden = ", ".join(
        f"{_REPLACE_EXCLUSION_LABELS.get(code, 'ограничения')} — {count}"
        for code, count in sorted(counts.items())
    )
    return {
        "replace_options": options,
        "replace_hidden_summary": hidden,
        "replace_hidden_count": len(candidates.excluded),
    }


def _persist_result(service: PlannerService, result: PlanResult, version: int) -> int | None:
    if result.plan is None and result.draft is None:
        return None
    return service.save_draft(result, expected_request_version=version)


def _is_replacement(document: MenuPlan | MenuDraft | None) -> bool:
    """Документ получен заменой блюда (P0-03), а не полной генерацией."""
    return document is not None and document.provenance is not None and (
        document.provenance.mode == "replacement"
    )


def _active_plan_id(session: Session, week: str) -> int | None:
    row = session.scalar(select(PlanRow).join(WeekRequestRow).where(
        WeekRequestRow.week_key == week, PlanRow.is_active == 1,
    ))
    return row.id if row is not None else None


def _previous_revision(
    session: Session,
    service: PlannerService,
    metadata: dict[str, int | str],
    week: str,
    document: MenuPlan | MenuDraft,
) -> tuple[int, MenuPlan | MenuDraft] | None:
    """Предыдущая ревизия периода — база «было» для блока «Что изменилось» (P0-03).

    Для замены берём сохранённую исходную ревизию (`provenance.base_plan_id`):
    после непринятого черновика следующая замена из активного меню должна
    сравниваться с активным меню, а не с отклонённым черновиком. Старые снимки
    без поля сравниваются с ближайшей предыдущей ревизией.
    """
    base_id = document.provenance.base_plan_id if document.provenance is not None else None
    if base_id is not None:
        base_row = session.get(PlanRow, base_id)
        if base_row is not None:
            base_week = session.scalar(
                select(WeekRequestRow.week_key).where(WeekRequestRow.id == base_row.week_request_id)
            )
            if base_week == week:
                return base_row.id, service.get_document(base_id)
    row = session.scalar(
        select(PlanRow).join(WeekRequestRow).where(
            WeekRequestRow.week_key == week,
            PlanRow.revision < int(metadata["revision"]),
        ).order_by(PlanRow.revision.desc()).limit(1),
    )
    return (row.id, service.get_document(row.id)) if row is not None else None


def _newest_draft_id(session: Session, week: str) -> int | None:
    """Самый свежий черновик периода."""
    return session.scalar(
        select(PlanRow.id).join(WeekRequestRow).where(
            WeekRequestRow.week_key == week, PlanRow.state == "draft",
        ).order_by(PlanRow.revision.desc()).limit(1),
    )


def _newest_replacement_draft_id(session: Session, service: PlannerService, week: str) -> int | None:
    """Свежий черновик-замена периода (для ссылки «Продолжить замену»)."""
    newest = _newest_draft_id(session, week)
    if newest is None:
        return None
    return newest if _is_replacement(service.get_document(newest)) else None


def _pending_replacement_id(session: Session, service: PlannerService, week: str) -> int | None:
    """Свежий непринятый черновик-замена поверх активного меню (P0-03)."""
    active = session.scalar(select(PlanRow).join(WeekRequestRow).where(
        WeekRequestRow.week_key == week, PlanRow.is_active == 1,
    ))
    if active is None:
        return None
    row = session.scalar(
        select(PlanRow).join(WeekRequestRow).where(
            WeekRequestRow.week_key == week, PlanRow.state == "draft",
            PlanRow.revision > active.revision,
        ).order_by(PlanRow.revision.desc()).limit(1),
    )
    if row is None:
        return None
    return row.id if _is_replacement(service.get_document(row.id)) else None


def _day_kcal(document: MenuPlan | MenuDraft) -> dict[tuple[int, str], Decimal]:
    """Сумма ккал по (день, участник) для сравнения ревизий."""
    totals: dict[tuple[int, str], Decimal] = {}
    for entry in document.entries:
        for portion in entry.portions or []:
            key = (entry.day, portion.member_id)
            totals[key] = totals.get(key, Decimal(0)) + portion.nutrients.kcal
    return totals


def _signed_number(value: Decimal, digits: int = 0) -> str:
    text = f"{value:+.{digits}f}" if digits else f"{value:+.0f}"
    return text.replace(".", ",")


def _replacement_changes(
    document: MenuPlan | MenuDraft, base: MenuPlan | MenuDraft | None,
) -> dict[str, Any]:
    """Блок «Что изменилось»: блюда и ккал по дням было/стало (P0-03)."""
    request = document.request_snapshot
    after_kcal = _day_kcal(document)
    before_kcal = _day_kcal(base) if base is not None else {}
    tolerance_pct = Decimal(request.kcal_tolerance_pct)
    rows: list[dict[str, Any]] = []
    for day in range(request.duration_days):
        for member in request.members:
            key = (day, member.id)
            if key not in after_kcal:
                continue
            after = after_kcal[key]
            before = before_kcal.get(key)
            target = member.kcal_target
            tolerance = target * tolerance_pct / 100
            out_of_range = abs(after - target) > tolerance
            if before is not None and before == after and not out_of_range:
                continue
            if before is None and not out_of_range:
                continue
            diff = after - target
            percent = (diff / target * 100) if target else Decimal(0)
            rows.append({
                "day_label": request.day_label(day),
                "member_label": member.label,
                "before": f"{before:.0f}" if before is not None else None,
                "after": f"{after:.0f}",
                "target": f"{target:.0f}",
                "deviation": _signed_number(diff),
                "deviation_pct": _signed_number(percent, digits=1),
                "out_of_range": out_of_range,
                "tolerance_pct": request.kcal_tolerance_pct,
            })
    slots: list[dict[str, str]] = []
    if base is not None:
        after_titles = {snap.recipe.id: snap.recipe.title_ru for snap in document.recipe_snapshots}
        before_titles = {snap.recipe.id: snap.recipe.title_ru for snap in base.recipe_snapshots}
        before_entries = {(e.day, e.meal, e.slot_index): e for e in base.entries}
        for entry in document.entries:
            old = before_entries.get((entry.day, entry.meal, entry.slot_index))
            if old is None or old.recipe_id == entry.recipe_id:
                continue
            label = request.day_label(entry.day)
            slot_label = request.slot_label(entry.meal, entry.slot_index)
            slots.append({
                "slot": f"{label} · {slot_label}",
                "before": before_titles.get(old.recipe_id, "—") if old.recipe_id else "—",
                "after": after_titles.get(entry.recipe_id, "—") if entry.recipe_id else "—",
            })
    return {"changes_rows": rows, "changes_slots": slots}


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
    week = text(form, "week")
    if text(form, "confirm_retry") != "on":
        with session_scope(_factory(request)) as session:
            pending_replacement = _newest_replacement_draft_id(
                session, PlannerService(session), week,
            )
        if pending_replacement is not None:
            raise HTTPException(
                409,
                "Повторный расчёт сделает черновик замены устаревшим и доступным только для чтения. "
                "Подтвердите повторный расчёт или выберите другое блюдо в форме замены.",
            )
    return _generate_week(request, week, integer(form, "version"))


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
        week = document.request_snapshot.week_key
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
            _, current_version = _request(ProfileService(session), week)
            if current_version != metadata["request_version"]:
                result = PlanResult(
                    status="invalid_request", draft=document if isinstance(document, MenuDraft) else None,
                    reasons=["Анкета изменилась; этот сохранённый черновик доступен только для чтения."],
                )
            else:
                result = service.get_result(id)
        replace_context = _replace_context(session, document)
        active_plan_id = _active_plan_id(session, week)
        replacement = _is_replacement(document)
        changes: dict[str, Any] = {"changes_rows": [], "changes_slots": []}
        if replacement:
            previous = _previous_revision(session, service, metadata, week, document)
            changes = _replacement_changes(document, previous[1] if previous is not None else None)
        fresh_draft_id = _newest_draft_id(session, week)
        fresh_is_replacement = (
            fresh_draft_id is not None and fresh_draft_id != id
            and _is_replacement(service.get_document(fresh_draft_id))
        )
        recipes = CatalogService(session).list_recipes(status="approved")
    return templates.TemplateResponse(request, "generate_result.html", {
        "week": week, "result": result, "document": document,
        "plan_id": id, "version": metadata["request_version"], "recipes": recipes,
        "snack_fallback": not any(SNACK_MEAL in recipe.meals for recipe in recipes),
        "ingredient_names": _snapshot_ingredient_names(document), "current_version": current_version,
        "archive": archive, "active_plan_id": active_plan_id, "is_replacement": replacement,
        "stale_draft_id": fresh_draft_id, "stale_is_replacement": fresh_is_replacement,
        **changes, **replace_context,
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
        confirm_kcal = text(form, "confirm_kcal") == "on"
        if result.status == "needs_confirmation":
            if not confirm_kcal:
                raise HTTPException(
                    409,
                    "Замена вывела калорийность дня за ±5%. Отметьте «Понимаю, что день выходит "
                    "за ±5% ккал», чтобы принять меню, или выберите другое блюдо.",
                )
        elif result.status != "ready":
            raise HTTPException(
                409, "Принять можно только готовое проверенное меню: " + "; ".join(result.reasons),
            )
        accepted_id = service.save_plan(
            result, expected_request_version=version, confirm_kcal=confirm_kcal,
        )
    return _redirect(f"/plan?id={accepted_id}")


def _snapshot_ingredient_names(document: MenuPlan | MenuDraft) -> dict[int, str]:
    return {
        ingredient.id: ingredient.name
        for snapshot in document.recipe_snapshots for ingredient in snapshot.ingredients.values()
    }


def _snapshot_ingredients(document: MenuPlan | MenuDraft) -> dict[int, Ingredient]:
    """Продукты из снимка меню: только чтение, без каталога и цен (P1-02)."""
    return {
        ingredient.id: ingredient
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


def _plan_warnings(plan: MenuPlan) -> list[str]:
    """Предупреждения для `/menu` и `/plan`: непроверенный состав и ослабленный «эконом».

    Fallback по составу фиксируется в `validation.issues` (`ingredient_data_missing`
    с текстом про состав); ослабление «эконома» в снимок плана не пишется, но
    его видно по использованным дорогим рецептам при `budget_mode == "economy"`.
    """
    warnings: list[str] = []
    for issue in plan.validation.issues:
        if issue.code == "ingredient_data_missing" and "состав" in issue.message:
            warnings.append(issue.message)
    if plan.request_snapshot.budget_mode == "economy":
        ingredients = _snapshot_ingredients(plan)
        recipes = {snapshot.recipe.id: snapshot.recipe for snapshot in plan.recipe_snapshots}
        for entry in plan.entries:
            if entry.recipe_id is None:
                continue
            recipe = recipes.get(entry.recipe_id)
            if recipe is not None and estimate_cost(recipe, ingredients).is_expensive:
                warnings.append(ECONOMY_WARNING)
                break
    return list(dict.fromkeys(warnings))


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
    purchase_items = (
        document.basket_quote.items if document.basket_quote is not None else shopping_list.items
    )
    context: dict[str, Any] = {
        "plan": document, "quote": document.basket_quote, "week": week, "plan_id": plan_id,
        "version": service.get_metadata(plan_id)["request_version"], "history": history,
        "read_only": read_only,
        "checks": service.shopping_checks(plan_id),
        "ingredient_names": _snapshot_ingredient_names(document),
        "shopping_list": shopping_list,
        # P1-02: единый порядок отделов и число позиций — для итоговой строки списка покупок.
        "department_order": sorted(
            dict.fromkeys(item.department for item in purchase_items),
            key=department_rank,
        ),
        "purchase_total": len(purchase_items),
        "observations": {
            item.idempotency_key: item for item in document.price_snapshot.observations
        } if document.price_snapshot is not None else {},
        "plan_warnings": _plan_warnings(document),
    }
    # P1-10: форма замены блюда доступна и на `/menu` (простого потока), а не
    # только на `/plan`: тот же `_replace_context`, что у `plan_view`.
    return _with_replace_context(session, context)


def _with_replace_context(session: Session, context: dict[str, Any]) -> dict[str, Any]:
    """Добавить в контекст плана форму замены блюда для `/menu` (P1-10).

    `/plan` добавляет `_replace_context` сам (`plan_view`); `/menu` из
    простого потока (`/start` → `/menu`) получает тот же контекст через
    `_plan_context`. Принятое (активное) меню редактируемо; архивная ревизия
    — только для чтения (форма не показывается, как на `/plan`).
    """
    active = session.scalar(select(PlanRow).join(WeekRequestRow).where(
        WeekRequestRow.week_key == context["week"], PlanRow.is_active == 1,
    ))
    editable = active is None or active.id == context["plan_id"]
    if editable and not context.get("read_only"):
        context.update(_replace_context(session, context["plan"]))
    else:
        context.update({
            "replace_options": [], "replace_hidden_summary": "",
            "replace_hidden_count": 0, "read_only": True,
        })
    context["replace_editable"] = editable and not context.get("read_only", False)
    return context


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
        context.update(_replace_context(session, context["plan"]))
        # P0-03: непринятая замена поверх активного меню — плашка «меню не изменилось».
        context["pending_replacement_id"] = _pending_replacement_id(
            session, PlannerService(session), context["week"],
        )
        recipes = CatalogService(session).list_recipes(status="approved")
        context["recipes"] = recipes
        context["snack_fallback"] = not any(SNACK_MEAL in recipe.meals for recipe in recipes)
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
        if meal_name not in ALL_MEALS:
            raise BadInputError("Неизвестный приём пищи")
        if not separator and meal_name == SNACK_MEAL:
            raw_index = text(form, "meal_index")
            if raw_index:
                try:
                    slot_index = int(raw_index)
                except ValueError:
                    raise BadInputError("Неизвестный перекус") from None
        specs = document.request_snapshot.slot_specs
        if (meal_name, slot_index) not in specs:
            raise BadInputError("Неизвестный приём пищи")
        meal = meal_name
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
        expected_version = int(result.diagnostics.get("request_version", integer(form, "version")))
        draft_id = _persist_result(service, result, expected_version)
        if draft_id is None:
            reason = "; ".join(result.reasons) or "Не удалось применить замену; выберите другое блюдо."
            raise BadInputError(reason)
    return _redirect(f"/preview?id={draft_id}")


def _decimal_input(value: Decimal | None) -> str:
    """Число для поля ввода без экспоненты и хвостовых нулей."""
    if value is None:
        return ""
    return f"{Decimal(value).normalize():f}"


def _on_hand_rows(
    shopping_list: ShoppingList,
    ingredients: dict[int, Ingredient],
    on_hand: list[OnHandItem],
) -> list[dict[str, Any]]:
    """Строки формы «Что уже есть дома»: продукты меню и текущие отметки (P2-04)."""
    checked_by_id = {item.ingredient_id: item for item in on_hand if item.enough}
    rows: list[dict[str, Any]] = []
    for item in shopping_list.items:
        entry = checked_by_id.get(item.ingredient_id)
        rows.append({
            "ingredient_id": item.ingredient_id,
            "name": item.name,
            "department": item.department,
            "needed_qty": item.quantity,
            "unit": item.unit,
            "unit_label": unit_label(item.unit),
            "ingredient": ingredients.get(item.ingredient_id),
            "checked": entry is not None,
            "qty_value": _decimal_input(entry.confirmed_for_qty) if entry is not None else "",
        })
    for home in shopping_list.home_items:
        ingredient = ingredients.get(home.ingredient_id)
        entry = checked_by_id.get(home.ingredient_id)
        rows.append({
            "ingredient_id": home.ingredient_id,
            "name": ingredient.name if ingredient is not None else f"Продукт #{home.ingredient_id}",
            "department": ingredient.department if ingredient is not None else "прочее",
            "needed_qty": home.needed_qty,
            "unit": home.unit,
            "unit_label": unit_label(home.unit),
            "ingredient": ingredient,
            "checked": True,
            "qty_value": _decimal_input(entry.confirmed_for_qty) if entry is not None else "",
        })
    rows.sort(key=lambda row: (
        department_rank(str(row["department"])), str(row["name"]), int(row["ingredient_id"]),
    ))
    return rows


def _plan_with_on_hand(session: Session, plan: MenuPlan) -> MenuPlan:
    """Копия плана с актуальным списком покупок по кладовой анкеты (P2-04).

    Сохранённый снимок в БД не меняется: кладовая живёт в `MenuRequest.on_hand`
    недели, поэтому список пересобирается при чтении.
    """
    if _has_price_data(plan):
        return plan
    found = ProfileService(session).get_week_request(plan.week_key)
    if found is None:
        return plan
    request, _ = found
    ingredients = _snapshot_ingredients(plan)
    effective = build_shopping_list(ingredient_needs(plan.entries), ingredients, request.on_hand)
    if effective == plan.shopping_list:
        return plan
    return plan.model_copy(update={"shopping_list": effective})


@router.get("/shopping", response_class=HTMLResponse)
def shopping(request: Request, week: str | None = None, id: int | None = None) -> Response:
    week, redirect = _week_or_home(week)
    if redirect is not None:
        return redirect
    with session_scope(_factory(request)) as session:
        context = _plan_page_context(session, week, id)
        if isinstance(context, RedirectResponse):
            return context
        document = context["plan"]
        if not isinstance(document, MenuPlan):
            raise HTTPException(409, "Это черновик; список покупок доступен только для принятого меню")
        plan = document
        profiles = ProfileService(session)
        found_request = profiles.get_week_request(plan.week_key)
        on_hand = (
            found_request[0].on_hand if found_request is not None else plan.request_snapshot.on_hand
        )
        on_hand_version = (
            found_request[1] if found_request is not None else int(context["version"])
        )
        ingredients = _snapshot_ingredients(plan)
        priced = _has_price_data(plan)
        if not priced:
            # P2-04: кладовая хранится в анкете недели и применяется к принятому
            # снимку при чтении, не переписывая историю ревизий.
            context["shopping_list"] = build_shopping_list(
                ingredient_needs(plan.entries), ingredients, on_hand,
            )
        shopping_list = cast(ShoppingList, context["shopping_list"])
        quote = context["quote"]
        purchase_items = quote.items if quote is not None else shopping_list.items
        context["department_order"] = sorted(
            dict.fromkeys(item.department for item in purchase_items), key=department_rank,
        )
        context["purchase_total"] = len(purchase_items)
        context["checked_count"] = sum(
            1 for item in purchase_items if context["checks"].get(item.ingredient_id, False)
        )
        context["shopping_ingredients"] = ingredients
        context["on_hand_version"] = on_hand_version
        context["on_hand_rows"] = (
            _on_hand_rows(shopping_list, ingredients, on_hand) if not priced else []
        )
    origin = request.query_params.get("from", "")
    if origin not in {"menu", "plan"}:
        origin = ""
    plan_id = context["plan_id"]
    context["back_origin"] = origin
    context["back_url"] = f"/menu?id={plan_id}" if origin == "menu" else f"/plan?id={plan_id}"
    return templates.TemplateResponse(request, "shopping.html", context)


@router.post("/shopping/check")
def shopping_check(request: Request, form: Posted) -> RedirectResponse:
    plan_id = integer(form, "plan_id")
    raw_ingredient = text(form, "ingredient_id")
    bulk = raw_ingredient in {"all", "none"}
    with session_scope(_factory(request)) as session:
        service = PlannerService(session)
        if bulk:
            # P1-02: «Отметить всё» / «Сбросить отметки» одним POST.
            service.set_shopping_checks(plan_id, text(form, "bought") == "on")
        else:
            ingredient_id = integer(form, "ingredient_id")
            checks = service.shopping_checks(plan_id)
            if checks.get(ingredient_id, False) != (text(form, "previous") == "1"):
                raise HTTPException(409, "Галочка уже изменена; обновите список")
            service.set_shopping_check(plan_id, ingredient_id, text(form, "bought") == "on")
    origin = text(form, "from", "")
    suffix = f"&from={origin}" if origin in {"menu", "plan"} else ""
    return _redirect(f"/shopping?id={plan_id}{suffix}")


@router.post("/shopping/on-hand")
def shopping_on_hand(request: Request, form: Posted) -> RedirectResponse:
    """Сохранить кладовую («что уже есть дома») для принятого меню (P2-04)."""
    plan_id = integer(form, "plan_id")
    with session_scope(_factory(request)) as session:
        document = PlannerService(session).get_document(plan_id)
        if not isinstance(document, MenuPlan):
            raise HTTPException(
                409, "Это черновик; отметить продукты дома можно только для принятого меню",
            )
        if _has_price_data(document):
            raise BadInputError(
                "Меню рассчитано с ценами; кладовая доступна в обычном меню без цен.",
            )
        profiles = ProfileService(session)
        found = profiles.get_week_request(document.week_key)
        if found is None:
            raise HTTPException(404, "Анкета периода не найдена")
        stored_request, version = found
        _version(version, integer(form, "version"))
        ingredients = _snapshot_ingredients(document)
        requirements = build_shopping_list(
            ingredient_needs(document.entries), ingredients, stored_request.on_hand,
        )
        needed: dict[int, tuple[str, str, Decimal, Unit]] = {}
        for item in requirements.items:
            needed[item.ingredient_id] = (item.name, item.department, item.quantity, item.unit)
        for home in requirements.home_items:
            ingredient = ingredients.get(home.ingredient_id)
            if ingredient is None:
                continue
            needed[home.ingredient_id] = (
                ingredient.name, ingredient.department, home.needed_qty, home.unit,
            )
        selected: list[int] = []
        for raw in form.getlist("on_hand"):
            cleaned = str(raw).strip()
            if not cleaned:
                continue
            try:
                ingredient_id = int(cleaned)
            except ValueError as exc:
                raise BadInputError("Неизвестный продукт в форме «Что уже есть дома».") from exc
            if ingredient_id in selected:
                continue
            if ingredient_id not in needed:
                raise BadInputError("Продукт не входит в список покупок этого меню.")
            selected.append(ingredient_id)
        items: list[OnHandItem] = []
        for ingredient_id in sorted(selected):
            name, _department, needed_qty, unit = needed[ingredient_id]
            raw_qty = text(form, f"qty_{ingredient_id}")
            raw_qty = raw_qty.replace("\u00a0", "").replace(" ", "").replace(",", ".")
            confirmed = needed_qty
            if raw_qty:
                try:
                    parsed = Decimal(raw_qty)
                except (ArithmeticError, ValueError) as exc:
                    raise BadInputError(
                        f"Количество для «{name}» указано не числом; введите число.",
                    ) from exc
                if not parsed.is_finite() or parsed <= 0:
                    raise BadInputError(f"Количество для «{name}» должно быть больше нуля.")
                confirmed = parsed
            items.append(OnHandItem(
                ingredient_id=ingredient_id, enough=True, confirmed_for_qty=confirmed, unit=unit,
            ))
        profiles.update_on_hand(document.week_key, items, expected_version=version)
    origin = text(form, "from", "")
    suffix = f"&from={origin}" if origin in {"menu", "plan"} else ""
    return _redirect(f"/shopping?id={plan_id}{suffix}")


# ---------------------------------------------------------- PDF (P1-09)
#
# Кэш PDF лежит в `out_dir` под внутренним латинским именем с хэшем снимка
# (`week-<week>-r<N>-<hash>.pdf`, у списка покупок ещё и хэш отметок «куплено»).
# Сменилась ревизия/снимок/отметки — сменилось имя файла, значит старый кэш
# не отдаётся. В `Content-Disposition` уходит читаемое русское имя (RFC 5987
# `filename*` Starlette добавляет сам для не-ASCII имени).


def _cached_pdf(target: Path, render: Callable[[Path], Path]) -> Path:
    """Отдать готовый PDF из кэша или сгенерировать его (повторный GET без рендера)."""
    if target.is_file() and target.stat().st_size > 0:
        log.info("web pdf: из кэша %s", target.name)
        return target
    return render(target)


@router.get("/pdf")
def pdf(request: Request, week: str | None = None, id: int | None = None) -> FileResponse:
    from app.services.report import download_name, menu_cache_name, render_pdf

    week, redirect = _week_or_home(week)
    if redirect is not None:
        return redirect  # type: ignore[return-value]
    with session_scope(_factory(request)) as session:
        context = _plan_page_context(session, week, id)
        if isinstance(context, RedirectResponse):
            return context  # type: ignore[return-value]
        plan = context["plan"]
        archive = bool(context.get("archive_note"))
        target = load_settings().path("out_dir") / menu_cache_name(plan)
        _cached_pdf(target, lambda path: render_pdf(plan, path))
    return FileResponse(
        target, media_type="application/pdf", filename=download_name(plan, revision_note=archive),
    )


@router.get("/shopping/pdf")
def shopping_pdf(request: Request, week: str | None = None, id: int | None = None) -> FileResponse:
    """PDF списка покупок (E2E-12): отдельный файл, не меню."""
    from app.services.report import (
        render_shopping_pdf,
        shopping_cache_name,
        shopping_download_name,
    )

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
        plan = _plan_with_on_hand(session, plan)
        checks = context["checks"]
        target = load_settings().path("out_dir") / shopping_cache_name(plan, checks)
        _cached_pdf(target, lambda path: render_shopping_pdf(plan, path, checks))
    return FileResponse(target, media_type="application/pdf", filename=shopping_download_name(plan))


_CATALOG_KINDS: tuple[str, ...] = ("recipe", "ingredient", "tool")
_CATALOG_PAGE_SIZE = 20
CatalogItem = Ingredient | Recipe | Tool


def _catalog_items(service: CatalogService, kind: str) -> list[CatalogItem]:
    items: list[CatalogItem] = []
    if kind == "ingredient":
        items.extend(service.list_ingredients())
    elif kind == "recipe":
        items.extend(service.list_recipes())
    else:
        items.extend(service.list_tools())
    return items


def _catalog_title(item: CatalogItem) -> str:
    """Название записи для поиска и списка: у рецепта — title_ru, у остальных — name."""
    return item.title_ru if isinstance(item, Recipe) else item.name


@router.get("/catalog", response_class=HTMLResponse)
def catalog(
    request: Request,
    kind: str | None = None,
    q: str | None = None,
    offset: int = 0,
    edit: str | None = None,
) -> HTMLResponse:
    """Каталог: постранично, с поиском; форма — только у выбранной записи (P1-03).

    Показывается порция записей выбранного вида (по умолчанию рецепты), а форма и полный
    JSON рендерятся лишь для записи из `?edit=kind:id` (или `?edit=kind:new`).
    """
    active_kind = kind if kind in _CATALOG_KINDS else "recipe"
    query = (q or "").strip()
    edit_kind, _, raw_id = (edit or "").partition(":")
    edit_target = raw_id.strip() if edit_kind == active_kind else ""
    is_new = edit_target == "new"
    with session_scope(_factory(request)) as session:
        service = CatalogService(session)
        all_items = _catalog_items(service, active_kind)
        if query:
            needle = query.casefold()
            all_items = [item for item in all_items if needle in _catalog_title(item).casefold()]
        total = len(all_items)
        start = max(0, min(offset, total))
        page = all_items[start:start + _CATALOG_PAGE_SIZE]
        editing: CatalogItem | None = None
        if edit_target and not is_new:
            editing = next(
                (item for item in all_items if str(item.id) == edit_target), None,
            )
        show_recipe_form = active_kind == "recipe" and (is_new or editing is not None)
        ingredient_names: dict[int, str] = {}
        if show_recipe_form:
            ingredient_names = {
                item.id: item.name for item in service.list_ingredients()
            }
    examples: dict[str, CatalogItem] = {
        "ingredient": Ingredient(id=0, name="Морковь", unit="g", department="овощи-фрукты"),
        "recipe": Recipe(id=0, revision=1, status="needs_review", title_ru="Морковь с чесноком",
                         source=SourceRef(name="manual", source_id="manual-example-1"),
                         nutrition=RecipeNutrition(
                             per_portion=Nutrients(kcal=Decimal("120")),
                             precision="manual",
                         )),
        "tool": Tool(id="grill_pan", name="Сковорода-гриль", kind="utensil"),
    }
    next_offset = start + _CATALOG_PAGE_SIZE
    return templates.TemplateResponse(request, "catalog.html", {
        "kind": active_kind,
        "kind_titles": {"recipe": "Карточки рецептов", "ingredient": "Ингредиенты",
                        "tool": "Инструменты"},
        "items": page,
        "total": total,
        "query": query,
        "offset": start,
        "prev_offset": max(0, start - _CATALOG_PAGE_SIZE),
        "has_prev": start > 0,
        "has_next": next_offset < total,
        "next_offset": next_offset,
        "editing": editing,
        "is_new": is_new,
        "edit_key": edit_target,
        "show_recipe_form": show_recipe_form,
        "ingredient_names": ingredient_names,
        "example": examples[active_kind],
        "example_recipe": examples["recipe"],
    })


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
    return _redirect("/catalog?kind=tool")


def _resolve_ingredient_names(form: FormData, service: CatalogService) -> FormData:
    """Простая форма шлёт название продукта из datalist (P1-03): подменяем на id справочника.

    Явный числовой `ingredient_id` (старые формы и тесты) остаётся как есть.
    """
    raw_ids = [str(value).strip() for value in form.getlist("ingredient_id")]
    if all(not raw or raw.isdigit() for raw in raw_ids):
        return form
    by_name = {
        item.name.strip().casefold(): item.id for item in service.list_ingredients()
    }
    items: list[tuple[str, str | UploadFile]] = []
    for key, value in form.multi_items():
        if key == "ingredient_id" and isinstance(value, str):
            cleaned = value.strip()
            if cleaned and not cleaned.isdigit():
                resolved = by_name.get(cleaned.casefold())
                if resolved is None:
                    raise BadInputError(
                        f"Продукт «{cleaned}» не найден в справочнике — выберите название из подсказок."
                    )
                value = str(resolved)
        items.append((key, value))
    return FormData(items)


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
                form = _resolve_ingredient_names(form, service)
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
    return _redirect(f"/catalog?kind={kind}" if kind in _CATALOG_KINDS else "/catalog")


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


# Признаки сбоя внешнего сервиса (таймаут/сеть/HTTP 5xx/невалидный ответ) в тексте
# `LentaMcpError`. Всё остальное — ответ сервиса по существу («адрес не разрешён»,
# «магазины не найдены») — это ошибка пользователя, а не 5xx (P1-07).
_MCP_UNAVAILABLE_MARKERS = (
    "недоступен", "попыток", "сетевая", "timeout", "timed out", "http 5xx", "json",
)
_MCP_NOT_FOUND_MARKERS = ("не найдены", "не разрешён", "не геокодируется")


def _mcp_failure_is_unavailable(exc: LentaMcpError) -> bool:
    """Сбой связи с MCP «Ленты» → 503; ответ «адрес не найден» → 400."""
    text = str(exc).casefold()
    if any(marker in text for marker in _MCP_NOT_FOUND_MARKERS):
        return False
    return any(marker in text for marker in _MCP_UNAVAILABLE_MARKERS)


@router.post("/stores/find")
def find_stores(request: Request, form: Posted) -> RedirectResponse:
    address = text(form, "address").strip()
    raw_latitude, raw_longitude = text(form, "latitude").strip(), text(form, "longitude").strip()
    try:
        location = LocationQuery.model_validate({
            "address": address or None,
            "coordinates": {"latitude": raw_latitude, "longitude": raw_longitude}
            if raw_latitude or raw_longitude else None,
        })
    except ValidationError as exc:
        raise BadInputError(
            "Укажите адрес словами или пару координат (широта и долгота числами)."
        ) from exc
    try:
        found = asyncio.run(_find_stores(location))
    except LentaMcpError as exc:
        log.warning("web stores/find: MCP не ответил: %s", exc)
        if _mcp_failure_is_unavailable(exc):
            raise HTTPException(
                503, "Сервис поиска магазинов временно недоступен. Введите точку вручную.",
                headers={"Retry-After": "30"},
            ) from exc
        where = address or f"{raw_latitude}, {raw_longitude}"
        raise BadInputError(
            f"По адресу «{where}» магазины не найдены. Проверьте адрес или введите точку вручную."
        ) from exc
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


# `/recipes` (P2-07): сколько карточек показываем за раз и максимум для ссылки «Показать ещё».
RECIPES_PAGE_SIZE = 20
_RECIPES_MAX_LIMIT = 200
_RECIPES_MEAL_ALIASES: dict[str, Meal] = {
    "zavtrak": "zavtrak", "завтрак": "zavtrak",
    "obed": "obed", "обед": "obed",
    "uzhin": "uzhin", "ужин": "uzhin",
}
# Значения фильтров: `key` — в адресе, `label` — подпись в списке (русский доменный язык).
_RECIPES_MEALS: tuple[tuple[str, str], ...] = (
    ("zavtrak", "Завтрак"), ("obed", "Обед"), ("uzhin", "Ужин"),
)


def _recipes_filter_text(value: str) -> str:
    """Строка фильтра из query: без краевых пробелов; слишком длинный ввод обрезаем."""
    return (value or "").strip()[:200]


def _recipes_filter_key(value: str) -> str:
    """Ключ дедупликации фильтра: регистр, пробелы и «ё» → «е»."""
    return " ".join(value.strip().casefold().replace("ё", "е").split())


def _recipes_filter_list(values: list[str] | None) -> tuple[str, ...]:
    """Значения мультифильтра из query: обрезка, без пустых и дублей, порядок сохраняется."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in values or ():
        value = _recipes_filter_text(raw)
        if not value:
            continue
        key = _recipes_filter_key(value)
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return tuple(result)


def _recipes_meal(value: str) -> Meal | None:
    """Приём пищи из query: `zavtrak`/`завтрак` → `zavtrak`; неизвестное — без фильтра."""
    raw = (value or "").strip().casefold().replace("ё", "е")
    return _RECIPES_MEAL_ALIASES.get(raw)


def _recipes_max_min(value: str) -> int | None:
    """Ограничение по времени в минутах; пустое или кривое значение — без фильтра."""
    try:
        minutes = int((value or "").strip())
    except ValueError:
        return None
    return minutes if minutes > 0 else None


def _recipes_sort(value: str) -> RecipeSort:
    candidate = (value or "").strip().casefold()
    return cast(RecipeSort, candidate) if candidate in RECIPE_SORTS else "id"


def _recipes_limit(value: str, default: int) -> int:
    """Размер страницы списка: 1.._RECIPES_MAX_LIMIT, кривое значение — по умолчанию."""
    try:
        limit = int((value or "").strip())
    except ValueError:
        return default
    return min(max(limit, 1), _RECIPES_MAX_LIMIT)


def _recipes_offset(value: str) -> int:
    """Сдвиг списка: неотрицательное целое, кривое значение — с начала списка."""
    try:
        return max(int((value or "").strip()), 0)
    except ValueError:
        return 0


@dataclass(frozen=True)
class _RecipesFilterOption:
    """Вариант мультиселекта фильтра: значение, подпись и признак выбора."""

    value: str
    label: str
    selected: bool = False

    @property
    def search(self) -> str:
        """Строка поиска по варианту: каноническое значение и подпись."""
        return f"{self.value} {self.label}"


def _recipes_tag_options(
    recipes: list[Recipe], selected: tuple[str, ...]
) -> tuple[_RecipesFilterOption, ...]:
    """Теги фильтра: из утверждённых рецептов плюс выбранные значения, порядок KNOWN_TAGS."""
    available: dict[str, str] = {}
    for recipe in recipes:
        for raw_tag in recipe.metadata.tags:
            tag = normalize_tag(raw_tag)
            if tag:
                available.setdefault(tag, tag)
    chosen: set[str] = set()
    for raw_tag in selected:
        tag = normalize_tag(raw_tag)
        if tag:
            available.setdefault(tag, tag)
            chosen.add(tag)
    known_order = {tag: index for index, tag in enumerate(KNOWN_TAGS)}
    ordered = sorted(
        available,
        key=lambda tag: (tag not in known_order, known_order.get(tag, 0), tag.casefold()),
    )
    return tuple(
        _RecipesFilterOption(value=tag, label=tag_label(tag), selected=tag in chosen)
        for tag in ordered
    )


def _recipes_diet_options(selected: tuple[str, ...]) -> tuple[_RecipesFilterOption, ...]:
    """Диеты фильтра: справочник DIET_CODES плюс выбранные значения вне справочника."""
    values = list(DIET_CODES)
    known_keys = {_recipes_filter_key(value) for value in values}
    for raw_value in selected:
        key = _recipes_filter_key(raw_value)
        if key and key not in known_keys:
            known_keys.add(key)
            values.append(raw_value)
    chosen = {_recipes_filter_key(value) for value in selected}
    return tuple(
        _RecipesFilterOption(
            value=value,
            label=diet_label(value),
            selected=_recipes_filter_key(value) in chosen,
        )
        for value in values
    )


@dataclass(frozen=True)
class _RecipesFilters:
    """Нормализованные фильтры списка рецептов (для шаблона и ссылки «Показать ещё»)."""

    q: str = ""
    meal: Meal | None = None
    max_min: int | None = None
    tag: tuple[str, ...] = ()
    diet: tuple[str, ...] = ()
    sort: RecipeSort = "id"
    liked: bool = False

    @property
    def active(self) -> bool:
        """Задан ли хотя бы один фильтр (для ссылки «Сбросить»)."""
        return bool(self.q or self.meal or self.max_min or self.tag or self.diet or self.liked) \
            or self.sort != "id"

    @property
    def active_count(self) -> int:
        """Количество активных фильтров (значений мультиселектов — по числу выбранных)."""
        return (
            int(bool(self.q))
            + int(self.meal is not None)
            + int(self.max_min is not None)
            + len(self.tag)
            + len(self.diet)
            + int(self.liked)
            + int(self.sort != "id")
        )

    def to_url(self, *, limit: int | None = None, offset: int = 0) -> str:
        """Адрес `/recipes` с непустыми фильтрами и пагинацией."""
        params: dict[str, object] = {}
        if self.q:
            params["q"] = self.q
        if self.meal is not None:
            params["meal"] = self.meal
        if self.max_min is not None:
            params["max_min"] = self.max_min
        if self.tag:
            params["tag"] = list(self.tag)
        if self.diet:
            params["diet"] = list(self.diet)
        if self.sort != "id":
            params["sort"] = self.sort
        if self.liked:
            params["liked"] = "1"
        if offset:
            params["offset"] = offset
        if limit is not None:
            params["limit"] = limit
        return "/recipes" + (f"?{urlencode(params, doseq=True)}" if params else "")


@router.get("/recipes", response_class=HTMLResponse)
def recipes_page(
    request: Request,
    q: str = "",
    meal: str = "",
    max_min: str = "",
    tag: Annotated[list[str] | None, Query()] = None,
    diet: Annotated[list[str] | None, Query()] = None,
    sort: str = "id",
    liked: str = "",
    limit: str = "",
    offset: str = "",
) -> HTMLResponse:
    """Список утверждённых рецептов: поиск, фильтры, сортировка и «Показать ещё» (P2-07).

    Все query-параметры нормализуются здесь: кривое значение (например `meal=abc`,
    `max_min=много` или пустой `tag`) не даёт 422, а просто не сужает выдачу.
    `tag`/`diet` принимают несколько значений (`?tag=суп&tag=выпечка`).
    """
    session_id = getattr(request.state, "session_id", None)
    page_limit = _recipes_limit(limit, RECIPES_PAGE_SIZE)
    page_offset = _recipes_offset(offset)
    filters = _RecipesFilters(
        q=_recipes_filter_text(q),
        meal=_recipes_meal(meal),
        max_min=_recipes_max_min(max_min),
        tag=_recipes_filter_list(tag),
        diet=_recipes_filter_list(diet),
        sort=_recipes_sort(sort),
        liked=liked == "1",
    )
    with session_scope(_factory(request)) as session:
        catalog = CatalogService(session)
        approved = catalog.list_recipes(status="approved")
        total = len(approved)
        tag_options = _recipes_tag_options(approved, filters.tag)
        diet_options = _recipes_diet_options(filters.diet)
        verdicts = (
            FeedbackService(session).aggregate_verdicts(session_id)
            if isinstance(session_id, str) and session_id else {}
        )
        # «Избранное» = лайки по всем слотам (`aggregate_verdicts`), без новой таблицы.
        liked_ids = frozenset(
            recipe_id for recipe_id, verdict in verdicts.items() if verdict == "like"
        )
        matched = catalog.list_recipes(status="approved", criteria=RecipeFilter(
            q=filters.q, meal=filters.meal, max_min=filters.max_min,
            tag=filters.tag, diet=filters.diet, sort=filters.sort,
            liked_ids=liked_ids if filters.liked else frozenset(),
        ))
        ingredients = catalog.list_ingredients()
    page_recipes = matched[page_offset:page_offset + page_limit]
    next_offset = page_offset + len(page_recipes)
    return templates.TemplateResponse(request, "recipes.html", {
        "recipes": page_recipes,
        "total": total,
        "found": len(matched),
        "shown": next_offset,
        "ingredient_names": {item.id: item.name for item in ingredients},
        "ingredients": {item.id: item for item in ingredients},
        "verdicts": verdicts,
        "filters": filters,
        "filters_active": filters.active,
        "tag_options": tag_options,
        "diet_options": diet_options,
        "meal_options": _RECIPES_MEALS,
        "sort_options": RECIPE_SORT_LABELS,
        "liked_count": len(liked_ids),
        "next_url": (
            filters.to_url(limit=page_limit, offset=next_offset)
            if next_offset < len(matched) else ""
        ),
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
        "ingredients": {item.id: item for item in ingredients},
    })

