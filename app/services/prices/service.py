"""PricesService: магазины, наблюдения цен, сопоставления, PriceSnapshot."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import IngredientMapRow, PriceObservationRow, StoreRow
from app.log import get_logger
from app.services.contracts import (
    IngredientMapping,
    PriceObservation,
    PriceSnapshot,
    StoreContext,
    StoreProduct,
)

log = get_logger(__name__)

DEFAULT_MAX_AGE_DAYS = 7


class PricesService:
    """Персистентность цен и снимков поверх SQLite (append-only наблюдения)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    # ---------------------------------------------------------------- stores

    def save_store(self, ctx: StoreContext) -> StoreContext:
        """Upsert по (chain, external_store_id, channel); возвращает ctx с id."""
        row = self._session.scalar(
            select(StoreRow).where(
                StoreRow.chain == ctx.chain,
                StoreRow.external_store_id == ctx.external_store_id,
                StoreRow.channel == ctx.channel,
            )
        )
        if row is None:
            row = StoreRow(
                chain=ctx.chain,
                external_store_id=ctx.external_store_id,
                channel=ctx.channel,
                context_json="",
            )
            self._session.add(row)
            self._session.flush()
            log.info("магазин сохранён: %s/%s (%s)", ctx.chain, ctx.external_store_id, row.id)
        saved = ctx.model_copy(update={"id": row.id})
        row.context_json = saved.model_dump_json()
        self._session.flush()
        return saved

    def get_store(self, store_id: int) -> StoreContext:
        row = self._session.get(StoreRow, store_id)
        if row is None:
            raise LookupError(f"магазин {store_id} не найден")
        return StoreContext.model_validate_json(row.context_json)

    # ----------------------------------------------------------- observations

    def add_observation(self, obs: PriceObservation) -> int:
        """Append-only; повтор idempotency_key — no-op, возвращает существующий id."""
        existing = self._session.scalar(
            select(PriceObservationRow).where(
                PriceObservationRow.idempotency_key == obs.idempotency_key
            )
        )
        if existing is not None:
            log.info("наблюдение %s уже есть (id=%s), дубликат не создан", obs.idempotency_key, existing.id)
            return existing.id
        row = PriceObservationRow(
            store_id=obs.store_id,
            sku=obs.sku,
            observed_at=obs.observed_at.isoformat(),
            price_kopecks=obs.price_kopecks,
            idempotency_key=obs.idempotency_key,
            document_json=obs.model_dump_json(),
        )
        self._session.add(row)
        self._session.flush()
        log.info("наблюдение цены: store=%s sku=%s %s коп.", obs.store_id, obs.sku, obs.price_kopecks)
        return row.id

    def set_manual_price(
        self,
        store_id: int,
        sku: str,
        price_kopecks: int,
        valid_until: date | None,
        loyalty_applicable: bool = False,
        conditions: str | None = None,
        product_snapshot: StoreProduct | None = None,
    ) -> int:
        """Ручная цена для магазина/SKU; приоритетнее автоматической до valid_until."""
        now = datetime.now(UTC)
        if product_snapshot is None:
            previous = [
                o for o in self._observations(store_id, sku)
                if o.product_snapshot is not None and o.observed_at <= now
            ]
            if previous:
                product_snapshot = max(previous, key=lambda o: o.observed_at).product_snapshot
        if product_snapshot is None:
            raise ValueError("ручная цена требует product_snapshot с фасовкой")
        key_src = f"manual|{store_id}|{sku}|{price_kopecks}|{valid_until}|{now.isoformat()}"
        obs = PriceObservation(
            store_id=store_id,
            sku=sku,
            observed_at=now,
            valid_until=valid_until,
            source="manual",
            price_kopecks=price_kopecks,
            price_kind="manual",
            loyalty_applicable=loyalty_applicable,
            conditions=conditions,
            product_snapshot=product_snapshot,
            idempotency_key=hashlib.sha256(key_src.encode()).hexdigest()[:32],
        )
        return self.add_observation(obs)

    def _observations(self, store_id: int, sku: str | None = None) -> list[PriceObservation]:
        stmt = select(PriceObservationRow).where(PriceObservationRow.store_id == store_id)
        if sku is not None:
            stmt = stmt.where(PriceObservationRow.sku == sku)
        rows = self._session.scalars(stmt).all()
        return [PriceObservation.model_validate_json(r.document_json) for r in rows]

    # --------------------------------------------------------------- mappings

    def propose_mapping(
        self, ingredient_id: int, store_id: int, sku: str, review_json: str = "{}"
    ) -> IngredientMapping:
        row = self._session.get(IngredientMapRow, (ingredient_id, store_id, sku))
        if row is None:
            row = IngredientMapRow(
                ingredient_id=ingredient_id,
                store_id=store_id,
                sku=sku,
                status="candidate",
                review_json=review_json,
            )
            self._session.add(row)
        else:
            row.status = "candidate"
            row.review_json = review_json
        self._session.flush()
        return IngredientMapping(ingredient_id=ingredient_id, store_id=store_id, sku=sku, status="candidate")

    def _set_mapping_status(self, ingredient_id: int, store_id: int, sku: str, status: str) -> None:
        row = self._session.get(IngredientMapRow, (ingredient_id, store_id, sku))
        if row is None:
            raise LookupError(f"mapping {ingredient_id}/{store_id}/{sku} не найден")
        row.status = status
        self._session.flush()

    def confirm_mapping(self, ingredient_id: int, store_id: int, sku: str) -> None:
        self._set_mapping_status(ingredient_id, store_id, sku, "confirmed")
        log.info("mapping подтверждён: ingredient=%s sku=%s", ingredient_id, sku)

    def reject_mapping(self, ingredient_id: int, store_id: int, sku: str) -> None:
        self._set_mapping_status(ingredient_id, store_id, sku, "rejected")

    def confirmed_mappings(self, store_id: int) -> list[IngredientMapping]:
        rows = self._session.scalars(
            select(IngredientMapRow).where(
                IngredientMapRow.store_id == store_id,
                IngredientMapRow.status == "confirmed",
            )
        ).all()
        return [
            IngredientMapping(
                ingredient_id=r.ingredient_id, store_id=r.store_id, sku=r.sku, status="confirmed"
            )
            for r in rows
        ]

    # --------------------------------------------------------------- snapshot

    @staticmethod
    def _select_effective(
        observations: list[PriceObservation],
        shopping_date: date,
        max_age_days: int,
        now: datetime,
        loyalty_card_enabled: bool = True,
    ) -> PriceObservation | None:
        """Действующее наблюдение: ручное (до valid_until) приоритетнее свежей автоматической."""
        known = [o for o in observations if o.observed_at <= now]
        if known and not max(known, key=lambda o: (o.observed_at, o.idempotency_key)).available:
            return None
        applicable = [
            o for o in observations
            if o.available and o.applicability_confirmed and o.observed_at <= now
            and (o.valid_until is None or o.valid_until >= shopping_date)
            and (
                (o.price_kind != "loyalty" and not (o.price_kind == "manual" and o.loyalty_applicable))
                or (loyalty_card_enabled and o.loyalty_applicable)
            )
        ]
        manual = [
            o
            for o in applicable
            if o.source == "manual" and (
                o.valid_until is not None
                or o.observed_at.date() + timedelta(days=max_age_days) >= shopping_date
            )
        ]
        if manual:
            return max(manual, key=lambda o: o.observed_at)
        auto = [
            o
            for o in applicable
            if o.source != "manual"
            and o.observed_at.date() + timedelta(days=max_age_days) >= shopping_date
        ]
        if auto:
            return max(auto, key=lambda o: o.observed_at)
        return None

    def _collect(
        self,
        store_id: int,
        shopping_date: date,
        max_age_days: int,
        now: datetime,
        loyalty_card_enabled: bool = True,
    ) -> tuple[list[IngredientMapping], list[PriceObservation], list[int], list[int]]:
        mappings = sorted(
            self.confirmed_mappings(store_id), key=lambda m: (m.ingredient_id, m.sku)
        )
        effective_by_sku: dict[str, PriceObservation] = {}
        missing: list[int] = []
        stale: list[int] = []
        for ingredient_id in sorted({m.ingredient_id for m in mappings}):
            found = False
            had_observations = False
            for m in (m for m in mappings if m.ingredient_id == ingredient_id):
                observations = self._observations(store_id, m.sku)
                had_observations = had_observations or bool(observations)
                chosen = self._select_effective(
                    observations, shopping_date, max_age_days, now, loyalty_card_enabled
                )
                if chosen is not None:
                    effective_by_sku[m.sku] = chosen
                    found = True
            if not found:
                (stale if had_observations else missing).append(ingredient_id)
        effective = sorted(effective_by_sku.values(), key=lambda o: (o.sku, o.observed_at))
        return mappings, effective, missing, stale

    def build_snapshot(
        self,
        store_id: int,
        shopping_date: date,
        loyalty_card_enabled: bool,
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    ) -> PriceSnapshot:
        """PriceSnapshot по confirmed mappings; не мутирует наблюдения."""
        store = self.get_store(store_id)
        now = datetime.now(UTC)
        mappings, observations, missing, stale = self._collect(
            store_id, shopping_date, max_age_days, now, loyalty_card_enabled
        )
        snapshot = PriceSnapshot(
            id="",
            as_of=now,
            shopping_date=shopping_date,
            max_age_days=max_age_days,
            store_context=store,
            loyalty_card_enabled=loyalty_card_enabled,
            observations=observations,
            mappings=mappings,
            missing=missing,
            stale=stale,
        )
        payload = snapshot.model_dump(mode="json")
        payload.pop("id")
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        snapshot_id = hashlib.sha256(canonical.encode()).hexdigest()[:16]
        log.info(
            "снимок цен %s: store=%s покрыто %s, stale %s, missing %s",
            snapshot_id,
            store_id,
            len(observations),
            len(stale),
            len(missing),
        )
        return snapshot.model_copy(update={"id": snapshot_id})

    def freshness_report(self, store_id: int) -> dict[str, list[int]]:
        """Свежесть цен по confirmed mappings на сегодня."""
        today = date.today()
        _, _, missing, stale = self._collect(
            store_id, today, DEFAULT_MAX_AGE_DAYS, datetime.now(UTC)
        )
        fresh = sorted(
            m.ingredient_id
            for m in self.confirmed_mappings(store_id)
            if m.ingredient_id not in missing and m.ingredient_id not in stale
        )
        return {"fresh": fresh, "stale": sorted(stale), "missing": sorted(missing)}
