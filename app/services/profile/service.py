"""ProfileService: профиль семьи и недельные анкеты MenuRequest.

Профиль — единственная строка (id=1) с optimistic lock по version.
Анкеты недель — по одной на week_key, полный документ MenuRequest
хранится в document_json без потери полей.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import FamilyProfileRow, WeekRequestRow
from app.log import get_logger
from app.services.contracts import FamilyProfile, MenuPeriod, MenuRequest, OnHandItem

log = get_logger(__name__)

_PROFILE_ROW_ID = 1
DEFAULT_SEED = 42


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ProfileService:
    def __init__(self, session: Session) -> None:
        self._session = session

    # ------------------------------------------------------------- профиль

    def get_profile(self) -> FamilyProfile | None:
        row = self._session.get(FamilyProfileRow, _PROFILE_ROW_ID)
        if row is None:
            return None
        return FamilyProfile.model_validate_json(row.document_json)

    def get_profile_version(self) -> int | None:
        row = self._session.get(FamilyProfileRow, _PROFILE_ROW_ID)
        return None if row is None else row.version

    def save_profile(
        self, profile: FamilyProfile, expected_version: int | None = None
    ) -> int:
        """Сохранить профиль; возвращает новую версию.

        expected_version=None — без проверки (первый запуск / перезапись).
        Неверная expected_version → ValueError (конкурентная правка).
        """
        profile = FamilyProfile.model_validate(profile.model_dump())
        row = self._session.get(FamilyProfileRow, _PROFILE_ROW_ID)
        if row is not None and expected_version is not None and row.version != expected_version:
            raise ValueError(
                f"конфликт версий профиля: ожидалась {expected_version}, в БД {row.version}"
            )
        new_version = 1 if row is None else row.version + 1
        payload = profile.model_dump_json()
        now = _now_iso()
        if row is None:
            self._session.add(
                FamilyProfileRow(
                    id=_PROFILE_ROW_ID, version=new_version, document_json=payload, updated_at=now
                )
            )
        else:
            row.version = new_version
            row.document_json = payload
            row.updated_at = now
        self._session.flush()
        log.info("профиль сохранён, версия %s", new_version)
        return new_version

    # ------------------------------------------------------ недельные анкеты

    def new_week_request(
        self, week_key: str | None = None, budget_kopecks: int | None = None,
        shopping_date: date | None = None, *, start_date: date | None = None, duration_days: int = 7,
        meals_per_day: int = 3, snacks_per_day: int = 0, snack_max_kcal: Decimal | None = None,
    ) -> MenuRequest:
        """Новая анкета недели из defaults профиля.

        on_hand и unresolved_wishes всегда пустые (06 §3: on_hand не
        копируется между неделями). Бюджет из профиля не берётся — это
        ответ текущей недели.
        """
        profile = self.get_profile()
        if profile is None:
            raise ValueError("профиль семьи не задан — сначала заполните настройки")
        if not profile.members:
            raise ValueError("в профиле нет участников — заполните настройки")
        period = MenuPeriod.from_key(week_key) if week_key is not None else MenuPeriod.model_validate({
            "start_date": start_date, "duration_days": duration_days,
        })
        if shopping_date is None:
            shopping_date = period.start_date - timedelta(days=1)
        return MenuRequest(
            **period.model_dump(),
            week_key=period.key,
            shopping_date=shopping_date,
            budget_kopecks=budget_kopecks,
            meals_per_day=meals_per_day,
            snacks_per_day=snacks_per_day,
            snack_max_kcal=snack_max_kcal,
            **profile.model_dump(exclude={"schema_version"}),
            on_hand=[],
            unresolved_wishes=[],
            seed=DEFAULT_SEED,
        )

    def with_current_profile(self, request: MenuRequest) -> MenuRequest:
        """Применить актуальную семью, не меняя сохранённые снимки и ответы периода."""
        profile = self.get_profile()
        if profile is None or not profile.members:
            raise ValueError("профиль семьи не задан — заполните участников в настройках")
        payload = request.model_dump()
        payload.update(profile.model_dump(exclude={"schema_version"}))
        payload["schema_version"] = 3
        return MenuRequest.model_validate(payload)

    def get_week_request(self, week_key: str) -> tuple[MenuRequest, int] | None:
        row = self._session.scalar(select(WeekRequestRow).where(WeekRequestRow.week_key == week_key))
        if row is None:
            return None
        return MenuRequest.model_validate_json(row.document_json), row.version

    def save_week_request(
        self, request: MenuRequest, expected_version: int | None = None
    ) -> int:
        """Сохранить анкету целиком (валидация MenuRequest уже пройдена типом)."""
        request = MenuRequest.model_validate({
            **request.model_dump(), "schema_version": 3,
        })  # защита от подмены типа
        row = self._session.scalar(
            select(WeekRequestRow).where(WeekRequestRow.week_key == request.week_key)
        )
        if row is not None and expected_version is not None and row.version != expected_version:
            raise ValueError(
                f"конфликт версий анкеты {request.week_key}: "
                f"ожидалась {expected_version}, в БД {row.version}"
            )
        new_version = 1 if row is None else row.version + 1
        payload = request.model_dump_json()
        now = _now_iso()
        if row is None:
            self._session.add(
                WeekRequestRow(
                    week_key=request.week_key,
                    version=new_version,
                    document_json=payload,
                    updated_at=now,
                )
            )
        else:
            row.version = new_version
            row.document_json = payload
            row.updated_at = now
        self._session.flush()
        log.info("анкета %s сохранена, версия %s", request.week_key, new_version)
        return new_version

    # -------------------------------------------------------------- on_hand

    def update_on_hand(
        self, week_key: str, items: list[OnHandItem], expected_version: int | None = None,
    ) -> MenuRequest:
        """Заменить список on_hand недели (P2-04).

        `expected_version` — версия анкеты, с которой работал пользователь;
        при расхождении `save_week_request` поднимает конфликт версий (409).
        """
        found = self.get_week_request(week_key)
        if found is None:
            raise ValueError(f"анкета {week_key} не найдена")
        request, version = found
        request = request.model_copy(update={"on_hand": list(items)})
        self.save_week_request(
            request,
            expected_version=version if expected_version is None else expected_version,
        )
        log.info("on_hand недели %s обновлён: %s позиций", week_key, len(items))
        return request

    def confirm_on_hand(
        self, week_key: str, ingredient_id: int, confirmed_for_qty: Decimal
    ) -> MenuRequest:
        """Подтвердить достаточность продукта для потребности confirmed_for_qty."""
        if not confirmed_for_qty.is_finite() or confirmed_for_qty <= 0:
            raise ValueError("confirmed_for_qty должен быть положительным")
        found = self.get_week_request(week_key)
        if found is None:
            raise ValueError(f"анкета {week_key} не найдена")
        request, version = found
        items: list[OnHandItem] = []
        hit = False
        for item in request.on_hand:
            if item.ingredient_id == ingredient_id:
                items.append(
                    item.model_copy(update={"enough": True, "confirmed_for_qty": confirmed_for_qty})
                )
                hit = True
            else:
                items.append(item)
        if not hit:
            raise ValueError(f"ингредиент {ingredient_id} не отмечен в on_hand недели {week_key}")
        request = request.model_copy(update={"on_hand": items})
        self.save_week_request(request, expected_version=version)
        log.info(
            "on_hand %s: ингредиент %s подтверждён для %s",
            week_key, ingredient_id, confirmed_for_qty,
        )
        return request


def check_home_confirmations(request: MenuRequest, needs: dict[int, Decimal]) -> list[int]:
    """Ингредиенты, чьи подтверждения дома устарели или отсутствуют.

    needs: ingredient_id -> суммарная потребность недели. Подтверждение
    годно, только если confirmed_for_qty >= need; иначе планировщик обязан
    снова показать количества пользователю (06 §3).
    """
    by_id = {item.ingredient_id: item for item in request.on_hand}
    outdated: list[int] = []
    for ingredient_id, need in sorted(needs.items()):
        item = by_id.get(ingredient_id)
        if (
            item is None
            or not item.enough
            or item.confirmed_for_qty is None
            or item.confirmed_for_qty < need
        ):
            outdated.append(ingredient_id)
    if outdated:
        log.info("анкета %s: устаревшие/отсутствующие подтверждения %s", request.week_key, outdated)
    return outdated
