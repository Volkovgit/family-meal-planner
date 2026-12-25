"""Простой поток меню: `/start` → `/menu` (спека 2026-12-07-simple-menu-flow).

Одна линейная страница вместо многошаговой анкеты: кто ест → что нельзя →
на сколько дней. Генерация идёт через `generate_quick_menu` (техника не
спрашивается, порции до трёх). Старые страницы остаются в админ-режиме;
`templates` и `_plan_context` импортируются из `pages` только для чтения.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import FormData

from app.db.session import session_scope
from app.errors import FieldError
from app.log import get_logger
from app.services.allergens import label as allergen_label
from app.services.allergens import normalize_allergens, unresolved_allergens
from app.services.contracts import FamilyProfile, Member, MenuPlan
from app.services.planner.preferences import MENU_PRESETS
from app.services.planner.quick import generate_quick_menu
from app.services.planner.service import PlannerService
from app.services.profile.service import ProfileService
from app.services.recipes.service import CatalogService
from app.web.form_validation import (
    ALLERGENS_MAX_LEN,
    ValidationIssue,
    form_for_members,
    parse_kcal,
    parse_members_safe,
    validate_members,
)
from app.web.forms import meal_settings_from_form
from app.web.preferences import ingredient_groups
from app.web.routes import pages
from app.web.routes.pages import _plan_context, templates
from app.web.security import posted_form

log = get_logger(__name__)
router = APIRouter()
Posted = Annotated[FormData, Depends(posted_form)]

_DURATIONS = {"7": 7, "31": 31}
# Префикс id строки участника: поле формы `member_<n>` — `name="member_id|<label>|<kcal>"`.
_MEMBER_FIELD_PREFIX = "member_"
_MEMBER_FIELD_SEP = "|"
Mode = Literal["simple", "advanced"]
# Поля, которых нет в простой форме: их отсутствие даёт дефолты, а старый POST без `mode` с
# любым из них разбирается как расширенный (совместимость с прежней формой и тестами).
_ADVANCED_FORM_FIELDS = (
    "excluded_ingredient_ids",
    "allergen_exclusions",
    "meals_per_day",
    "add_snacks",
    "snacks_per_day",
    "snack_max_kcal",
    "budget_mode",
    "max_total_min",
    "difficulty",
    "cook_servings",
    "exclude_spicy",
    "prefer_light",
    "avoid_oven",
    "cook_two_days",
)


def _get_mode(mode: str | None, preset: str | None) -> Mode:
    """Режим GET `/start`: явный `mode`; старые ссылки с `preset` открывают расширенный."""
    if mode == "simple":
        return "simple"
    if mode == "advanced":
        return "advanced"
    return "advanced" if preset else "simple"


def _form_mode(form: FormData) -> Mode:
    """Режим POST `/start`: поле формы `mode`, иначе — по наличию расширенных полей."""
    raw = str(form.get("mode", "")).strip()
    if raw == "simple":
        return "simple"
    if raw == "advanced":
        return "advanced"
    if any(form.get(name) is not None for name in _ADVANCED_FORM_FIELDS):
        return "advanced"
    return "simple"


def _simple_meal_settings() -> dict[str, Any]:
    """Приёмы пищи простого режима: 3 основных приёма и 0 перекусов."""
    return {"meals_per_day": 3, "snacks_per_day": 0, "snack_max_kcal": None}


@router.get("/")
def home(request: Request, week: str | None = None, period_unknown: bool = False) -> Response:
    """Главная: без периода — простой старт, с периодом — история и анкета.

    У `/?week=…` (ссылки плашек, редиректы старых экранов, история периодов)
    остаётся прежний экран периода: он вызывается прямо из `pages.index`.
    Роутер подключается раньше `pages`, поэтому сам направляет запрос.
    """
    if week is None:
        return RedirectResponse("/start", status_code=303)
    return pages.index(request, week=week, period_unknown=period_unknown)


def _factory(request: Request) -> sessionmaker[Session]:
    return request.app.state.session_factory  # type: ignore[no-any-return]


def _members(form: FormData) -> list[Member]:
    """Пары member_id/member_label/member_kcal с лимитами P0-04; пустые строки пропускаются.

    Ошибка бросается как `FieldError` с ключами `member_label:N`/`member_kcal:N`,
    чтобы маршрут перерисовал форму с введёнными значениями и сообщениями у полей.
    Проверка идёт по всем строкам сразу: пользователь видит все проблемные поля.
    """
    rows = _raw_member_rows(form)
    try:
        validate_members(form_for_members(rows))
    except ValidationIssue as exc:
        raise _member_rows_error(rows, exc) from exc
    members: list[Member] = []
    seen: set[str] = set()
    for row in rows:
        raw_id, raw_label, raw_kcal = row["id"], row["label"], row["kcal"]
        if not any((raw_id, raw_label, raw_kcal)):
            continue
        kcal_value, _ = parse_kcal(raw_kcal)
        if kcal_value is None:
            continue
        # Переданный id переиспользуем, иначе генерируем новый; повтор id — тот же человек.
        resolved = raw_id or f"m{uuid4().hex[:8]}"
        if resolved in seen:
            continue
        seen.add(resolved)
        members.append(Member(id=resolved, label=raw_label, kcal_target=kcal_value))
    return members


def _member_rows_error(rows: list[dict[str, str]], exc: ValidationIssue) -> FieldError:
    """`ValidationIssue` → `FieldError` с сохранёнными строками `/start`."""
    errors = dict(exc.field_errors)
    first_key = next(iter(errors), "member_label:0")
    field = first_key.split(":", 1)[0]
    return FieldError(
        exc.message,
        field=field,
        anchor="members",
        field_errors=errors,
        values=_rows_to_context(rows),
    )


def _raw_member_rows(form: FormData) -> list[dict[str, str]]:
    """Строки участников из формы без потери ввода.

    Видимые `member_label`/`member_kcal` приоритетнее: без JS скрытые
    `member_<n>` остаются со старыми значениями. Скрытые поля `member_<n>` =
    `id|label|kcal` — запасной формат для старых POST без видимых полей; из них
    же берётся id, если соответствующий `member_id` пуст.
    """
    packed = _packed_member_rows(form)
    ids = [str(value).strip() for value in form.getlist("member_id")]
    labels = [str(value).strip() for value in form.getlist("member_label")]
    kcals = [str(value).strip() for value in form.getlist("member_kcal")]
    if labels and kcals and len(labels) == len(kcals):
        rows: list[dict[str, str]] = []
        for index, (label, kcal) in enumerate(zip(labels, kcals, strict=True)):
            member_id = ids[index] if index < len(ids) else ""
            if not member_id and len(packed) == len(labels):
                member_id = packed[index]["id"]
            rows.append({"id": member_id, "label": label, "kcal": kcal})
        return rows
    if packed and len(packed) >= max(len(ids), len(labels), len(kcals)):
        return packed
    if len(ids) == len(labels) == len(kcals):
        return [
            {"id": member_id, "label": label, "kcal": kcal}
            for member_id, label, kcal in zip(ids, labels, kcals, strict=True)
        ]
    return parse_members_safe(form)


def _packed_member_rows(form: FormData) -> list[dict[str, str]]:
    """Разобрать скрытые поля `member_<n>`; если их нет — пустой список."""
    rows: list[dict[str, str]] = []
    for key in form:
        if not key.startswith(_MEMBER_FIELD_PREFIX) or key == "member_id":
            continue
        raw = str(form.get(key, ""))
        parts = raw.split(_MEMBER_FIELD_SEP, 2)
        if len(parts) < 3:
            continue
        rows.append({"id": parts[0], "label": parts[1], "kcal": parts[2]})
    return rows


def _rows_to_context(rows: list[dict[str, str]]) -> dict[str, object]:
    """Данные формы для перерисовки `/start` при ошибке (P0-04)."""
    return {
        "rows": [{"id": row["id"], "label": row["label"], "kcal": row["kcal"]} for row in rows]
        or [{"id": "", "label": "", "kcal": ""}],
    }


def _excluded(form: FormData, known_ids: set[int]) -> list[int]:
    excluded: list[int] = []
    for value in form.getlist("excluded_ingredient_ids"):
        try:
            ingredient_id = int(str(value))
        except (TypeError, ValueError) as exc:
            raise FieldError(
                "Неизвестный продукт", field="excluded_ingredient_ids", anchor="excluded",
            ) from exc
        if ingredient_id not in known_ids:
            raise FieldError(
                "Неизвестный продукт", field="excluded_ingredient_ids", anchor="excluded",
            )
        excluded.append(ingredient_id)
    return excluded


def _duration(form: FormData) -> Literal[7, 31]:
    value = str(form.get("duration_days", "7")).strip()
    if value not in _DURATIONS:
        raise FieldError("Выберите 7 или 31 день", field="duration_days", anchor="duration")
    return 7 if value == "7" else 31


_ALLERGEN_HINT = "молоко, яйца, рыба, орехи, арахис, глютен, пшеница, соя, кунжут, горчица"
_BUDGET_MODES = {"any": "любой", "economy": "эконом"}
_DIFFICULTIES = {"easy": "только простые", "medium": "несложные", "hard": "любой сложности"}
_MAX_MINUTES_LIMIT = 1440
_MAX_COOK_SERVINGS = 50


def _budget_mode(form: FormData) -> str:
    """Режим «эконом» без расчёта цен: «any» (любой) или «economy» (эконом)."""
    value = str(form.get("budget_mode", "any")).strip() or "any"
    if value not in _BUDGET_MODES:
        raise FieldError("Выберите уровень бюджета: любой или эконом", field="budget_mode", anchor="budget")
    return value


def _optional_int(form: FormData, name: str, *, label: str, limit: int) -> int | None:
    """Необязательное целое из формы: пусто — None, не число/вне 1..limit — ошибка."""
    raw = str(form.get(name, "")).strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise FieldError(f"{label}: введите целое число от 1 до {limit}", field=name, anchor=name) from exc
    if value < 1 or value > limit:
        raise FieldError(f"{label}: введите целое число от 1 до {limit}", field=name, anchor=name)
    return value


def _max_total_min(form: FormData) -> int | None:
    """Мягкое предпочтение «до N минут» (P2-02); пусто — без предпочтения."""
    return _optional_int(
        form, "max_total_min", label="Время готовки", limit=_MAX_MINUTES_LIMIT,
    )


def _cook_servings(form: FormData) -> int | None:
    """«Сколько порций готовим» (P2-02); пусто — по числу участников."""
    return _optional_int(
        form, "cook_servings", label="Число порций", limit=_MAX_COOK_SERVINGS,
    )


def _difficulty(form: FormData) -> str | None:
    """Допустимый максимум сложности блюд (P2-02); пусто — любой."""
    value = str(form.get("difficulty", "")).strip()
    if not value:
        return None
    if value not in _DIFFICULTIES:
        raise FieldError(
            "Выберите сложность блюд: простые, несложные или любую", field="difficulty", anchor="difficulty",
        )
    return value


def _flag(form: FormData, name: str) -> bool:
    """Флажок формы: ``True``, если отмечен (значение не ``0``/``false``/пусто)."""
    raw = str(form.get(name, "")).strip().lower()
    return raw not in {"", "0", "false", "off", "no"}


def _additional_allergens(form: FormData) -> list[str]:
    """Аллергены, введённые на `/start` сверх настроек семьи.

    Значения нормализуются в коды справочника; нераспознанный аллерген —
    ошибка с подсказкой, а не молчаливое игнорирование.
    """
    raw = str(form.get("allergen_exclusions", "")).strip()
    if not raw:
        return []
    if len(raw) > ALLERGENS_MAX_LEN:
        raise FieldError(
            f"Список аллергенов должен быть не длиннее {ALLERGENS_MAX_LEN} символов",
            field="allergen_exclusions",
            anchor="allergen",
        )
    values = [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]
    unknown = unresolved_allergens(values)
    if unknown:
        names = ", ".join(f"«{item}»" for item in unknown)
        raise FieldError(
            f"Не распознан аллерген: {names}. Укажите один из известных: {_ALLERGEN_HINT} — "
            "или отметьте продукты в списке ниже.",
            field="allergen_exclusions",
            anchor="allergen",
        )
    return normalize_allergens(values)


def _number_text(value: Decimal) -> str:
    """Калорийность без хвостовых нулей: 2000, 2000.5."""
    return f"{value.normalize():f}"


def _member_rows(profile: FamilyProfile | None) -> list[dict[str, str]]:
    """Строки участников для формы: из профиля семьи или одна пустая."""
    if profile is None or not profile.members:
        return [{"id": "", "label": "", "kcal": ""}]
    return [
        {"id": member.id, "label": member.label, "kcal": _number_text(member.kcal_target)}
        for member in profile.members
    ]


def _rows_payload(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Строки участников для скрытых полей `member_<n>` (P0-04)."""
    return [
        {
            "id": row.get("id", ""),
            "label": row.get("label", ""),
            "kcal": str(row.get("kcal", "")),
        }
        for row in rows
    ]


def _profile_summary(profile: FamilyProfile | None) -> dict[str, object]:
    """Краткая строка «Из настроек семьи: …», нераспознанные аллергены и флаг ограничений."""
    if profile is None:
        return {
            "profile_summary": None,
            "unknown_profile_allergens": [],
            "has_profile_restrictions": False,
        }
    has_restrictions = bool(
        profile.allergen_exclusions or profile.excluded_ingredient_ids or profile.dislikes or profile.diet
    )
    parts: list[str] = []
    if profile.members:
        parts.append(", ".join(
            f"{member.label} — {_number_text(member.kcal_target)} ккал"
            for member in profile.members
        ))
    if profile.excluded_ingredient_ids:
        parts.append(f"исключено продуктов: {len(profile.excluded_ingredient_ids)}")
    normalized = normalize_allergens(profile.allergen_exclusions)
    if normalized:
        parts.append("аллергены: " + ", ".join(allergen_label(code) for code in normalized))
    if profile.diet:
        parts.append(f"диета: {profile.diet}")
    if not parts:
        return {
            "profile_summary": None,
            "unknown_profile_allergens": [],
            "has_profile_restrictions": has_restrictions,
        }
    return {
        "profile_summary": " · ".join(parts),
        "unknown_profile_allergens": unresolved_allergens(profile.allergen_exclusions),
        "has_profile_restrictions": has_restrictions,
    }


def _form_context(session: Session) -> dict[str, object]:
    ingredients = CatalogService(session).list_ingredients()
    return {
        "ingredients": ingredients,
        "ingredient_groups": ingredient_groups(ingredients),
    }


def _start_context(
    session: Session,
    *,
    profile: FamilyProfile | None = None,
    rows: list[dict[str, str]] | None = None,
    selected_excluded_ids: list[int] | None = None,
    additional_allergens: str = "",
    duration_days: int = 7,
    meals_per_day: int = 3,
    add_snacks: bool = False,
    snacks_per_day: int = 1,
    snack_max_kcal: str = "150",
    budget_mode: str = "any",
    max_total_min: int | str | None = None,
    difficulty: str | None = None,
    cook_servings: int | str | None = None,
    exclude_spicy: bool = False,
    prefer_light: bool = False,
    avoid_oven: bool = False,
    cook_two_days: bool = False,
    preset_key: str = "",
    preset_hint: str = "",
    error_fields: dict[str, str] | None = None,
    field_error: str | None = None,
    form_error: dict[str, str] | None = None,
    mode: str = "simple",
) -> dict[str, object]:
    """Контекст `start.html`: справочник, профиль семьи и сохранённый ввод формы.

    P0-04: `error_fields` — сообщения у полей (`member_label:0`, `allergen_exclusions`, …);
    `field_error`/`form_error` — общий текст ошибки и сырые значения формы для перерисовки.
    `mode` — `simple` или `advanced` (неизвестное значение сводится к `simple`).
    """
    selected_mode: Mode = "advanced" if mode == "advanced" else "simple"
    context = _form_context(session)
    context.update(_profile_summary(profile))
    has_member_error = bool(error_fields) and any(
        key.startswith("member") for key in (error_fields or {})
    )
    rendered_rows = rows if rows is not None else _member_rows(profile)
    allowed_budget = form_error.get("budget_mode", budget_mode) if form_error else budget_mode
    allowed_difficulty = form_error.get("difficulty", difficulty) if form_error else difficulty
    context.update(
        members=rendered_rows,
        member_errors=_indexed_errors(error_fields or {}, "member_"),
        selected_excluded_ids=list(selected_excluded_ids or []),
        additional_allergens=additional_allergens,
        allergen_hint=_ALLERGEN_HINT,
        duration_days=duration_days,
        meals_per_day=meals_per_day,
        add_snacks=add_snacks,
        snacks_per_day=snacks_per_day,
        snack_max_kcal=snack_max_kcal,
        budget_mode=allowed_budget if allowed_budget in _BUDGET_MODES else "any",
        max_total_min=max_total_min if max_total_min not in (None, "") else "",
        difficulty=allowed_difficulty if allowed_difficulty in _DIFFICULTIES else "",
        cook_servings=cook_servings if cook_servings not in (None, "") else "",
        exclude_spicy=exclude_spicy,
        prefer_light=prefer_light,
        avoid_oven=avoid_oven,
        cook_two_days=cook_two_days,
        menu_presets=list(MENU_PRESETS.values()),
        preset_key=preset_key,
        preset_hint=preset_hint,
        mode=selected_mode,
        error_fields=dict(error_fields or {}),
        field_error=field_error or "",
        has_member_error=has_member_error,
    )
    return context


def _indexed_errors(error_fields: dict[str, str], prefix: str) -> dict[str, dict[str, str]]:
    """Ключи вида `member_label:0` → `{"0": {"member_label": "…"}}` для шаблона."""
    result: dict[str, dict[str, str]] = {}
    for key, message in error_fields.items():
        if not key.startswith(prefix) or ":" not in key:
            continue
        field, index = key.rsplit(":", 1)
        result.setdefault(index, {})[field] = message
    return result


def _raw_form_values(form: FormData) -> dict[str, str]:
    """Сырые значения `/start` для сохранения ввода при ошибке (P0-04)."""
    return {
        "additional_allergens": str(form.get("allergen_exclusions", "")).strip(),
        "snack_max_kcal": str(form.get("snack_max_kcal", "")).strip(),
        "budget_mode": str(form.get("budget_mode", "any")).strip() or "any",
        "max_total_min": str(form.get("max_total_min", "")).strip(),
        "difficulty": str(form.get("difficulty", "")).strip(),
        "cook_servings": str(form.get("cook_servings", "")).strip(),
    }


def _excluded_from_form(form: FormData) -> list[int]:
    """Выбранные в форме исключения для перерисовки (без проверки справочника)."""
    result: list[int] = []
    for value in form.getlist("excluded_ingredient_ids"):
        try:
            result.append(int(str(value)))
        except (TypeError, ValueError):
            continue
    return result


def _int_or_none(value: str) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _form_error_values(error: FieldError, form: FormData) -> dict[str, object]:
    """Сырые значения формы из `error.values` (P0-04) для контекста `start.html`."""
    merged: dict[str, object] = dict(_raw_form_values(form))
    merged.update(error.values or {})
    raw = form.get("duration_days")
    if raw in _DURATIONS:
        merged["duration_days"] = _DURATIONS[raw]
    return merged


def _render_start_error(
    request: Request, form: FormData, error: FieldError,
) -> HTMLResponse:
    """Перерисовать `/start` с введёнными значениями и сообщениями у полей (HTTP 400)."""
    mode = _form_mode(form)
    values = _form_error_values(error, form)
    rows = values.get("rows")
    row_list: list[dict[str, str]] = (
        [{str(key): str(value) for key, value in row.items()} for row in rows]
        if isinstance(rows, list)
        else _raw_member_rows(form)
    )
    snack_kcal = str(values.get("snack_max_kcal", "") or "")
    meals_per_day = _int_or_none(str(form.get("meals_per_day", ""))) or 3
    add_snacks = "add_snacks" in form
    snacks_per_day = _int_or_none(str(form.get("snacks_per_day", ""))) or 1
    duration = values.get("duration_days")
    duration_days = duration if duration in (7, 31) else 7
    with session_scope(_factory(request)) as session:
        profile = ProfileService(session).get_profile()
        context = _start_context(
            session,
            profile=profile,
            rows=row_list,
            selected_excluded_ids=_excluded_from_form(form),
            additional_allergens=str(values.get("additional_allergens", "")),
            duration_days=duration_days if isinstance(duration_days, int) else 7,
            meals_per_day=min(6, max(3, meals_per_day)),
            add_snacks=add_snacks,
            snacks_per_day=min(3, max(1, snacks_per_day)),
            snack_max_kcal=snack_kcal,
            budget_mode=str(values.get("budget_mode", "any")),
            max_total_min=str(values.get("max_total_min", "")) or None,
            difficulty=str(values.get("difficulty", "")) or None,
            cook_servings=str(values.get("cook_servings", "")) or None,
            exclude_spicy=_flag(form, "exclude_spicy"),
            prefer_light=_flag(form, "prefer_light"),
            avoid_oven=_flag(form, "avoid_oven"),
            cook_two_days=_flag(form, "cook_two_days"),
            mode=mode,
            error_fields=dict(error.field_errors),
            field_error=error.user_message,
            form_error={
                "budget_mode": str(values.get("budget_mode", "")),
                "difficulty": str(values.get("difficulty", "")),
            },
        )
    context.update(problems=[])
    log.info("web start: ошибка формы %s — %s", error.field, error.user_message)
    return templates.TemplateResponse(request, "start.html", context, status_code=400)


@router.get("/start", response_class=HTMLResponse)
def start(request: Request, mode: str | None = None, preset: str | None = None) -> HTMLResponse:
    """Форма старта: участники из профиля; `?mode=simple|advanced`, `?preset=` без JS."""
    selected_mode = _get_mode(mode, preset)
    chosen = MENU_PRESETS.get(preset or "")
    extra: dict[str, object] = {}
    if chosen is not None:
        values = chosen.values
        extra = {
            "budget_mode": values.get("budget_mode", "any"),
            "max_total_min": int(values["max_total_min"]) if values.get("max_total_min") else None,
            "difficulty": values.get("difficulty") or None,
            "cook_servings": int(values["cook_servings"]) if values.get("cook_servings") else None,
            "exclude_spicy": bool(values.get("exclude_spicy")),
            "prefer_light": bool(values.get("prefer_light")),
            "avoid_oven": bool(values.get("avoid_oven")),
            "preset_key": chosen.key,
            "preset_hint": chosen.hint,
        }
    with session_scope(_factory(request)) as session:
        profile = ProfileService(session).get_profile()
        context = _start_context(
            session, profile=profile,
            selected_excluded_ids=list(profile.excluded_ingredient_ids) if profile else [],
            mode=selected_mode,
            **extra,  # type: ignore[arg-type]
        )
    context.update(problems=[], error_fields={}, field_error="", form_error={})
    return templates.TemplateResponse(request, "start.html", context)


@router.post("/start", response_class=HTMLResponse)
def create_menu(request: Request, form: Posted) -> Response:
    """Собрать меню по простому ответу: ready → `/menu?id=N`, иначе причины.

    P0-04: ошибка валидации перерисовывает форму с введёнными значениями и
    сообщением у поля (HTTP 400), а не уходит на общую страницу ошибок.
    """
    selected_mode = _form_mode(form)
    advanced = selected_mode == "advanced"
    try:
        members = _members(form)
        duration = _duration(form)
        if advanced:
            meal_settings = meal_settings_from_form(form)
            additional_allergens = _additional_allergens(form)
            budget_mode = _budget_mode(form)
            max_total_min = _max_total_min(form)
            difficulty = _difficulty(form)
            cook_servings = _cook_servings(form)
        else:
            meal_settings = _simple_meal_settings()
            additional_allergens = []
            budget_mode = "any"
            max_total_min = None
            difficulty = None
            cook_servings = None
    except FieldError as exc:
        return _render_start_error(request, form, exc)
    exclude_spicy = _flag(form, "exclude_spicy") if advanced else False
    prefer_light = _flag(form, "prefer_light") if advanced else False
    avoid_oven = _flag(form, "avoid_oven") if advanced else False
    cook_two_days = _flag(form, "cook_two_days") if advanced else False
    with session_scope(_factory(request)) as session:
        excluded: list[int] = []
        if advanced:
            known_ids = {ingredient.id for ingredient in CatalogService(session).list_ingredients()}
            try:
                excluded = _excluded(form, known_ids)
            except FieldError as exc:
                return _render_start_error(request, form, exc)
        generation = generate_quick_menu(
            session, members=members, excluded_ingredient_ids=excluded,
            duration_days=duration, session_id=request.state.session_id,
            meals_per_day=meal_settings["meals_per_day"],
            snacks_per_day=meal_settings["snacks_per_day"],
            snack_max_kcal=meal_settings["snack_max_kcal"],
            allergen_exclusions=additional_allergens,
            budget_mode=budget_mode,
            max_total_min=max_total_min,
            difficulty=difficulty,
            cook_servings=cook_servings,
            exclude_spicy=exclude_spicy,
            prefer_light=prefer_light,
            avoid_oven=avoid_oven,
            cook_two_days=cook_two_days,
            relax_no_repeat=not advanced,
        )
        plan_id = generation.plan_id
        result = generation.result
        profile = ProfileService(session).get_profile()
        applied_excluded = sorted(
            set(excluded) | (set(profile.excluded_ingredient_ids) if profile else set())
        )
        context = _start_context(
            session,
            profile=profile,
            mode=selected_mode,
            rows=[
                {"id": member.id, "label": member.label, "kcal": _number_text(member.kcal_target)}
                for member in members
            ],
            selected_excluded_ids=applied_excluded,
            additional_allergens=str(form.get("allergen_exclusions", "")).strip(),
            duration_days=duration,
            meals_per_day=meal_settings["meals_per_day"],
            add_snacks=meal_settings["snacks_per_day"] > 0,
            snacks_per_day=max(1, meal_settings["snacks_per_day"]),
            snack_max_kcal=(
                _number_text(meal_settings["snack_max_kcal"])
                if meal_settings["snack_max_kcal"] is not None else "150"
            ),
            budget_mode=budget_mode,
            max_total_min=max_total_min,
            difficulty=difficulty,
            cook_servings=cook_servings,
            exclude_spicy=exclude_spicy,
            prefer_light=prefer_light,
            avoid_oven=avoid_oven,
            cook_two_days=cook_two_days,
        )
    log.info("web start: дней=%s, статус=%s, план=%s", duration, result.status, plan_id)
    if plan_id is not None:
        return RedirectResponse(f"/menu?id={plan_id}", status_code=303)
    context.update(
        problems=result.reasons or ["Не удалось подобрать меню; попробуйте изменить условия."],
        error_fields={},
        field_error="",
        form_error={},
    )
    return templates.TemplateResponse(request, "start.html", context, status_code=200)


def _draft_problems(document: object) -> list[str]:
    """Причины, по которым меню осталось черновиком (без 500)."""
    problems = list(getattr(document, "issues", []) or [])
    validation = getattr(document, "validation", None)
    if validation is not None and not validation.ok:
        problems.extend(issue.message for issue in validation.issues)
    return problems or ["Меню не удалось составить полностью; попробуйте другие условия."]


@router.get("/menu", response_class=HTMLResponse)
def menu(request: Request, id: int) -> Response:
    """Меню по id: сетка дней × приёмы, ккал на человека и ссылки на PDF/покупки."""
    with session_scope(_factory(request)) as session:
        service = PlannerService(session)
        metadata = service.get_metadata(id)
        document = service.get_document(id)
        if metadata["state"] == "draft" or not isinstance(document, MenuPlan):
            return templates.TemplateResponse(request, "menu.html", {
                "plan": None, "plan_id": id, "period": document.request_snapshot,
                "problems": _draft_problems(document),
            })
        context = _plan_context(session, None, id)
        if isinstance(context, RedirectResponse):
            return context
    return templates.TemplateResponse(request, "menu.html", {
        **context, "period": document.request_snapshot,
    })
