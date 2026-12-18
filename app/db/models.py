"""SQLAlchemy-модели по 02-data-schemas §6.

JSON-документы — источник правды; колонки-индексы дублируют только то,
что нужно для выборок. Снимки MenuPlan не редактируются после принятия.
"""
from __future__ import annotations

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class IngredientRow(Base):
    __tablename__ = "ingredients"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)


class ToolRow(Base):
    __tablename__ = "tools"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)


class RecipeRow(Base):
    __tablename__ = "recipes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[str] = mapped_column(Text, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("revision > 0"),
        CheckConstraint("status IN ('raw','needs_review','approved','hidden')"),
        UniqueConstraint("source", "source_id"),
        Index("idx_recipe_status", "status"),
    )


class StoreRow(Base):
    __tablename__ = "stores"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chain: Mapped[str] = mapped_column(Text, nullable=False)
    external_store_id: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    context_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (UniqueConstraint("chain", "external_store_id", "channel"),)


class IngredientMapRow(Base):
    __tablename__ = "ingredient_map"
    ingredient_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ingredients.id"), primary_key=True
    )
    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.id"), primary_key=True
    )
    sku: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    review_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('candidate','confirmed','rejected')"),
    )


class PriceObservationRow(Base):
    __tablename__ = "price_observations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    store_id: Mapped[int] = mapped_column(Integer, ForeignKey("stores.id"), nullable=False)
    sku: Mapped[str] = mapped_column(Text, nullable=False)
    observed_at: Mapped[str] = mapped_column(Text, nullable=False)
    price_kopecks: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("price_kopecks >= 0"),
        Index("idx_price_lookup", "store_id", "sku", "observed_at"),
    )


class FamilyProfileRow(Base):
    __tablename__ = "family_profile"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("id = 1"),
        CheckConstraint("version > 0"),
    )


class WeekRequestRow(Base):
    __tablename__ = "week_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    week_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (CheckConstraint("version > 0"),)


class PlanRow(Base):
    __tablename__ = "plans"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    week_request_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("week_requests.id"), nullable=False
    )
    request_version: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("revision > 0"),
        CheckConstraint("state IN ('draft','accepted','superseded')"),
        CheckConstraint("is_active IN (0,1)"),
        CheckConstraint("is_active = 0 OR state = 'accepted'"),
        UniqueConstraint("week_request_id", "revision"),
        Index("idx_active_plan", "week_request_id", unique=True,
              sqlite_where=(is_active == 1)),
    )


class ShoppingCheckRow(Base):
    __tablename__ = "shopping_checks"
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("plans.id"), primary_key=True)
    ingredient_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ingredients.id"), primary_key=True
    )
    bought: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (CheckConstraint("bought IN (0,1)"),)


class RecipeUsageRow(Base):
    """Событие: рецепт вошёл в принятый план (спека «статистика использования»)."""

    __tablename__ = "recipe_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("recipes.id"), nullable=False
    )
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("plans.id"), nullable=False)
    week_key: Mapped[str] = mapped_column(Text, nullable=False)
    used_at: Mapped[str] = mapped_column(Text, nullable=False)
    servings: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        UniqueConstraint("plan_id", "recipe_id"),
        Index("idx_usage_recipe", "recipe_id", "used_at"),
    )


class RecipeFeedbackRow(Base):
    """Локальная оценка рецепта в сессии без авторизации."""

    __tablename__ = "recipe_feedback"
    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("recipes.id"), primary_key=True
    )
    meal_slot: Mapped[str] = mapped_column(
        Text, primary_key=True, default="any", server_default="any",
    )
    verdict: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("verdict IN ('like','dislike')"),
        CheckConstraint("meal_slot IN ('any','zavtrak','obed','uzhin','perekus')"),
        Index("idx_feedback_recipe", "recipe_id"),
    )


class RecipeReportRow(Base):
    """Сообщение об ошибке в составе рецепта (P2-12).

    Полезный текст хранится в конверте `document_json` (`schema_version=1`);
    колонки `recipe_id`/`status`/`created_at` нужны для выборок админ-списка.
    """

    __tablename__ = "recipe_reports"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("recipes.id"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="new")
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('new','seen','resolved')"),
        Index("idx_recipe_reports_recipe", "recipe_id", "created_at"),
    )


class CookedMarkRow(Base):
    """Отметка «приготовлено» для слота меню на странице «Сегодня» (P2-08).

    Полезные данные (момент готовки, рецепт, подпись слота) — в конверте
    `document_json` (`schema_version=1`); колонки нужны для выборок и
    идемпотентности: повторная отметка того же слота той же сессией
    обновляет `cooked_at`, а не создаёт дубль.
    """

    __tablename__ = "cooked_marks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("plans.id"), nullable=False)
    day: Mapped[int] = mapped_column(Integer, nullable=False)
    meal: Mapped[str] = mapped_column(Text, nullable=False)
    slot_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    session_id: Mapped[str] = mapped_column(Text, nullable=False)
    cooked_at: Mapped[str] = mapped_column(Text, nullable=False)
    document_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("day >= 0 AND day <= 30"),
        CheckConstraint("meal IN ('zavtrak','obed','uzhin','priem','perekus')"),
        CheckConstraint("slot_index >= 0 AND slot_index <= 3"),
        UniqueConstraint(
            "plan_id", "day", "meal", "slot_index", "session_id",
            name="uq_cooked_marks_slot_session",
        ),
        Index("idx_cooked_marks_plan_day", "plan_id", "day"),
    )


class JobLogRow(Base):
    __tablename__ = "jobs_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[str] = mapped_column(Text, nullable=False)
    finished_at: Mapped[str | None] = mapped_column(Text)
    details_json: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("status IN ('running','ok','partial','error','cancelled')"),
    )
