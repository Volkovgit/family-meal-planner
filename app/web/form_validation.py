"""Общие правила валидации веб-форм `/start` и `/setup` (P0-04).

Модуль не зависит от `app.web.forms`, чтобы `forms.py` мог переиспользовать
правила без циклического импорта. Каждая ошибка несёт понятный русский текст,
имя поля формы (`field`) и `anchor` блока для прокрутки. Формы показывают
сообщения у полей (`error_fields`), сохраняют введённые значения и отвечают
HTTP 400 вместо общей страницы `error.html`.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from starlette.datastructures import FormData, UploadFile

MEMBER_LABEL_MAX = 80
KCAL_MIN = Decimal("1")
KCAL_MAX = Decimal("20000")
ALLERGENS_MAX_LEN = 100
DIET_MAX_LEN = 50
LATITUDE_MIN = Decimal("-90")
LATITUDE_MAX = Decimal("90")
LONGITUDE_MIN = Decimal("-180")
LONGITUDE_MAX = Decimal("180")
SNACK_KCAL_MIN = Decimal("1")
SNACK_KCAL_MAX = KCAL_MAX
NO_REPEAT_MIN = 2
NO_REPEAT_MAX = 14
MEALS_PER_DAY_MIN = 3
MEALS_PER_DAY_MAX = 6
SNACKS_PER_DAY_MIN = 1
SNACKS_PER_DAY_MAX = 3

KCAL_MESSAGE = "Калорийность должна быть от 1 до 20000 ккал"
LABEL_MESSAGE = "Имя участника должно быть от 1 до 80 символов"
KCAL_MISSING_MESSAGE = "Укажите имя и калорийность каждого человека"
MEMBERS_MESSAGE = "Укажите имя и калорийность каждого человека"
DUPLICATE_MEMBER_MESSAGE = "Идентификаторы участников должны различаться"
ALLERGENS_TOO_LONG_MESSAGE = "Список аллергенов должен быть не длиннее 100 символов"
DIET_TOO_LONG_MESSAGE = "Название диеты должно быть не длиннее 50 символов"
LATITUDE_MESSAGE = "Широта должна быть числом от -90 до 90"
LONGITUDE_MESSAGE = "Долгота должна быть числом от -180 до 180"
NO_REPEAT_MESSAGE = "Число дней без повторов должно быть от 2 до 14"
MEALS_PER_DAY_MESSAGE = "Число основных приёмов пищи должно быть целым от 3 до 6"
SNACKS_PER_DAY_MESSAGE = "Число перекусов должно быть целым от 1 до 3"
SNACK_KCAL_MESSAGE = "Лимит калорий одного перекуса должен быть числом от 1 до 20000"
SNACK_LIMIT_MISSING_MESSAGE = "Укажите лимит калорий одного перекуса на человека (например, 150)"


class ValidationIssue(Exception):
    """Ошибка поля формы: сообщение, `field` и якорь блока для прокрутки."""

    def __init__(
        self,
        message: str,
        *,
        field: str | None = None,
        anchor: str | None = None,
        field_errors: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.field = field
        self.anchor = anchor
        self.field_errors = dict(field_errors or ({field: message} if field else {}))


def form_text(form: FormData, key: str, default: str = "") -> str:
    return str(form.get(key, default)).strip()


def _decimal(raw: str) -> Decimal | None:
    """Decimal из строки формы или None, если не число."""
    cleaned = raw.strip().replace(",", ".").replace("\u00a0", "").replace(" ", "")
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None
    return value


def parse_kcal(raw: str) -> tuple[Decimal | None, str | None]:
    """Калорийность участника: конечный Decimal от 1 до 20000 или текст ошибки."""
    value = _decimal(raw)
    if value is None or not value.is_finite():
        return None, KCAL_MESSAGE
    if value < KCAL_MIN or value > KCAL_MAX:
        return None, KCAL_MESSAGE
    return value, None


def validate_label(raw: str) -> str | None:
    """Имя участника после strip: 1..80 символов; иначе None."""
    label = raw.strip()
    if not label or len(label) > MEMBER_LABEL_MAX:
        return None
    return label


def label_error(raw: str) -> str | None:
    """Текст ошибки имени участника или None, если имя корректно."""
    label = raw.strip()
    if not label:
        return "Укажите имя участника"
    if len(label) > MEMBER_LABEL_MAX:
        return LABEL_MESSAGE
    return None


def parse_members(form: FormData) -> list[dict[str, str]]:
    """Сырые строки участников из формы (пустые строки пропускаются).

    Возвращает `id`, `label`, `kcal` — в том виде, в каком они пришли, чтобы
    перерисовать форму без потери ввода.
    """
    ids = form.getlist("member_id")
    labels = form.getlist("member_label")
    kcals = form.getlist("member_kcal")
    if not (len(ids) == len(labels) == len(kcals)):
        raise ValidationIssue(
            MEMBERS_MESSAGE,
            field="member_label",
            anchor="members",
            field_errors={"member_label:0": MEMBERS_MESSAGE, "member_kcal:0": MEMBERS_MESSAGE},
        )
    members: list[dict[str, str]] = []
    for member_id, label, kcal in zip(ids, labels, kcals, strict=True):
        raw_id, raw_label, raw_kcal = str(member_id).strip(), str(label).strip(), str(kcal).strip()
        if not any((raw_id, raw_label, raw_kcal)):
            continue
        members.append({"id": raw_id, "label": raw_label, "kcal": raw_kcal})
    return members


def form_for_members(rows: list[dict[str, str]]) -> FormData:
    """Собрать `FormData` из строк участников (для `validate_members`)."""
    items: list[tuple[str, str | UploadFile]] = []
    for row in rows:
        items.append(("member_id", row.get("id", "")))
        items.append(("member_label", row.get("label", "")))
        items.append(("member_kcal", row.get("kcal", "")))
    return FormData(items)


def validate_members(form: FormData) -> list[dict[str, str]]:
    """Проверить участников `/start`: лимиты имени и калорийности для каждого.

    Возвращает строки с непустыми полями; все ошибки собираются в
    `ValidationIssue.field_errors` (ключи `member_label:N` и `member_kcal:N`),
    а не только первая — пользователь видит все проблемные строки сразу.
    """
    rows = parse_members(form)
    issues: dict[str, str] = {}
    for index, member in enumerate(rows):
        label, kcal = member["label"], member["kcal"]
        if not label and not kcal:
            # Строка только с id или пустая: имя и калорийность не указаны.
            issues[f"member_label:{index}"] = MEMBERS_MESSAGE
            issues[f"member_kcal:{index}"] = MEMBERS_MESSAGE
            continue
        error = label_error(label)
        if error is not None:
            issues[f"member_label:{index}"] = error
        if not kcal:
            issues[f"member_kcal:{index}"] = KCAL_MISSING_MESSAGE
        else:
            _, kcal_error = parse_kcal(kcal)
            if kcal_error is not None:
                issues[f"member_kcal:{index}"] = kcal_error
    if not rows:
        issues["member_label:0"] = MEMBERS_MESSAGE
        issues["member_kcal:0"] = MEMBERS_MESSAGE
    if issues:
        first = next(iter(issues))
        raise ValidationIssue(
            issues[first], field=first.split(":")[0], anchor="members", field_errors=issues,
        )
    return rows


def validate_member_rows(form: FormData) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Для `/start`: вернуть строки ввода и словарь ошибок по индексам.

    Ошибки ключуются как `member_label:0`, `member_kcal:1`, … — сообщения
    полей для `FieldError.field_errors`. Если ошибок нет, словарь пуст.
    """
    try:
        members = validate_members(form)
    except ValidationIssue as exc:
        return parse_members_safe(form), dict(exc.field_errors)
    return members, {}


def parse_members_safe(form: FormData) -> list[dict[str, str]]:
    """Строки формы даже при несовпадении длин списков (для перерисовки)."""
    ids = [str(value).strip() for value in form.getlist("member_id")]
    labels = [str(value).strip() for value in form.getlist("member_label")]
    kcals = [str(value).strip() for value in form.getlist("member_kcal")]
    count = max(len(ids), len(labels), len(kcals))
    rows: list[dict[str, str]] = []
    for index in range(count):
        rows.append({
            "id": ids[index] if index < len(ids) else "",
            "label": labels[index] if index < len(labels) else "",
            "kcal": kcals[index] if index < len(kcals) else "",
        })
    return rows or [{"id": "", "label": "", "kcal": ""}]


def validate_allergens_len(raw: str) -> str | None:
    """Длина поля аллергенов (до 100 символов); иначе текст ошибки."""
    if len(raw.strip()) > ALLERGENS_MAX_LEN:
        return ALLERGENS_TOO_LONG_MESSAGE
    return None


def validate_diet_len(raw: str) -> str | None:
    """Длина поля диеты (до 50 символов); иначе текст ошибки."""
    if len(raw.strip()) > DIET_MAX_LEN:
        return DIET_TOO_LONG_MESSAGE
    return None


def parse_coordinate(raw: str) -> Decimal | None:
    value = _decimal(raw)
    if value is None or not value.is_finite():
        return None
    return value


def validate_location(latitude: str, longitude: str) -> dict[str, str]:
    """Поля координат: широта −90..90, долгота −180..180; пустые — допустимы."""
    errors: dict[str, str] = {}
    lat_raw, lon_raw = latitude.strip(), longitude.strip()
    if lat_raw:
        lat = parse_coordinate(lat_raw)
        if lat is None or lat < LATITUDE_MIN or lat > LATITUDE_MAX:
            errors["latitude"] = LATITUDE_MESSAGE
    if lon_raw:
        lon = parse_coordinate(lon_raw)
        if lon is None or lon < LONGITUDE_MIN or lon > LONGITUDE_MAX:
            errors["longitude"] = LONGITUDE_MESSAGE
    if ((lat_raw and not lon_raw) or (lon_raw and not lat_raw)) and not errors:
        errors["longitude" if lat_raw else "latitude"] = (
            "Укажите обе координаты: широту и долготу"
        )
    return errors


def validate_no_repeat(raw: str) -> tuple[int | None, str | None]:
    """Число дней без повторов: целое 2..14."""
    cleaned = raw.strip()
    if not cleaned:
        return None, NO_REPEAT_MESSAGE
    try:
        value = int(cleaned)
    except ValueError:
        return None, NO_REPEAT_MESSAGE
    if value < NO_REPEAT_MIN or value > NO_REPEAT_MAX:
        return None, NO_REPEAT_MESSAGE
    return value, None
