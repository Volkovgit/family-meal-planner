"""Офлайн-проверки настоящего локального HTTP-процесса на synthetic-каталоге."""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import main
from app.config import DEFAULTS, Settings
from app.db.models import JobLogRow, PlanRow, PriceObservationRow
from app.db.session import session_scope
from app.services.contracts import (
    MEALS,
    FamilyProfile,
    Ingredient,
    MenuDraft,
    MenuPlan,
    Nutrients,
    OnHandItem,
    PortionRules,
    PriceObservation,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    ScaleRules,
    SourceRef,
    StoreContext,
    StoreProduct,
)
from app.services.planner.service import PlannerService
from app.services.prices.lenta_mcp import LentaMcpClient
from app.services.prices.service import PricesService
from app.services.profile.service import ProfileService
from app.services.recipes.seed_tools import seed
from app.services.recipes.service import CatalogService
from app.web.preferences import ingredient_groups
from app.web.routes import pages
from app.web.security import LocalOnlyMiddleware

Fields = dict[str, str | list[str]]


class FormReader(HTMLParser):
    def __init__(self, action: str) -> None:
        super().__init__(convert_charrefs=True)
        self.action = action
        self.active = False
        self.fields: dict[str, list[str]] = {}
        self.textarea: str | None = None
        self.select: str | None = None
        self.options: list[tuple[str, bool]] = []
        self.groups: dict[tuple[str, str], dict[str, str | None]] = {}

    def add(self, name: str, value: str) -> None:
        self.fields.setdefault(name, []).append(value)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "form":
            self.active = attributes.get("action") == self.action
        if not self.active:
            return
        if tag == "button" and attributes.get("data-ingredient-group"):
            self.groups[
                (attributes.get("data-target-name") or "", attributes["data-ingredient-group"] or "")
            ] = attributes
        name = attributes.get("name")
        if tag == "input" and name:
            kind = attributes.get("type", "text")
            if kind not in {"checkbox", "radio"} or "checked" in attributes:
                self.add(name, attributes.get("value") or ("on" if kind == "checkbox" else ""))
        if tag == "textarea":
            self.textarea = name
        if tag == "select":
            self.select = name
            self.options = []
        if tag == "option" and self.select:
            self.options.append((attributes.get("value") or "", "selected" in attributes))

    def handle_data(self, data: str) -> None:
        if self.active and self.textarea:
            values = self.fields.setdefault(self.textarea, [""])
            values[0] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea":
            self.textarea = None
        if tag == "select" and self.select:
            self.add(self.select, next((value for value, chosen in self.options if chosen),
                                       self.options[0][0] if self.options else ""))
            self.select = None
        if tag == "form":
            self.active = False


def fields(client: TestClient, path: str, action: str) -> Fields:
    response = client.get(path)
    assert response.status_code == 200, response.text
    reader = FormReader(action)
    reader.feed(response.text)
    return {name: values if len(values) > 1 else values[0] for name, values in reader.fields.items()}


def post(client: TestClient, path: str, data: Fields) -> Any:
    values: Fields = {"csrf_token": client.cookies.get("mp_csrf", ""), **data}
    return client.post(path, content=urlencode(values, doseq=True),
                       headers={"Content-Type": "application/x-www-form-urlencoded"}, follow_redirects=False)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    values = dict(DEFAULTS)
    for key in ("db_path", "backup_dir", "log_dir", "out_dir", "raw_dir", "imports_dir", "seed_dir",
                "source_checks_dir"):
        values[key] = str(tmp_path / ("web.db" if key == "db_path" else key))
    settings = Settings(values=values)
    monkeypatch.setattr(main, "load_settings", lambda: settings)
    monkeypatch.setattr(pages, "load_settings", lambda: settings)
    # Native PDF setup remains in the real renderer; HTTP fixture needs no GUI libraries.
    monkeypatch.setattr(main, "setup_native_libs", lambda settings: None)
    with TestClient(main.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as http:
        assert http.get("/").status_code == 200
        yield http


def factory(client: TestClient) -> sessionmaker[Session]:
    return cast(sessionmaker[Session], cast(FastAPI, client.app).state.session_factory)


def seed_synthetic(
    client: TestClient, *, home: bool = False, cooking_minutes: int | None = 30,
) -> tuple[str, int]:
    with session_scope(factory(client)) as session:
        seed(session)
        catalog = CatalogService(session)
        ingredient = catalog.add_ingredient(Ingredient(
            id=0, name="Synthetic крупа", unit="g", department="бакалея", composition_reviewed=True,
            aliases=["крупа"],
        ))
        store = PricesService(session).save_store(StoreContext(
            id=0, chain="lenta", external_store_id="synthetic", address="Synthetic адрес", channel="lo",
            resolution_source="manual", resolved_at=datetime.now(UTC),
        ))
        for meal, kcal in zip(MEALS, ("450", "600", "450"), strict=True):
            per_portion = Nutrients(kcal=Decimal(kcal), protein_g=Decimal(15), fat_g=Decimal(15),
                                     carbs_g=Decimal(60))
            for index in range(3):
                recipe = Recipe(
                    id=0, revision=1, status="needs_review", title_ru=f"Synthetic {meal} {index}",
                    source=SourceRef(
                        name="test", source_id=f"{meal}-{index}",
                        url=f"https://example.test/recipes/{meal}-{index}",
                    ),
                    ingredients=[
                        RecipeIngredient(ingredient_id=ingredient.id, quantity=Decimal(200), unit="g"),
                    ],
                    tool_ids=["stove", "pot"],
                    steps=["Промойте крупу и залейте водой из таблицы ингредиентов.",
                           "Доведите до кипения, убавьте огонь и варите под крышкой 15 минут."],
                    base_servings=Decimal(4), portion_weight_g=Decimal(300),
                    nutrition=RecipeNutrition(
                        per_portion=per_portion, per_100g=per_portion.scaled(Decimal(1) / 3),
                        precision="manual",
                    ),
                    metadata=RecipeMetadata(
                        primary_meal=meal, meal_types=[meal],
                        total_min=cooking_minutes, active_min=cooking_minutes,
                    ),
                    portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal(2), step=Decimal("0.25")),
                    scale_rules=ScaleRules(scalable=True, min=Decimal("0.5"), max=Decimal(3)),
                )
                saved = catalog.add_recipe(recipe)
                catalog.approve_recipe(saved.id)
        prices = PricesService(session)
        prices.set_manual_price(store.id, "synthetic", 9999, None, product_snapshot=StoreProduct(
            sku="synthetic", name="Synthetic крупа 900 г", unit="g", sale_kind="pack", pack_qty=Decimal(900),
            composition_reviewed=True,
        ))
        prices.propose_mapping(ingredient.id, store.id, "synthetic")
        prices.confirm_mapping(ingredient.id, store.id, "synthetic")
        profile = FamilyProfile(
            members=[{"id": "anna", "label": "Анна", "kcal_target": Decimal(1800)},
                     {"id": "boris", "label": "Борис", "kcal_target": Decimal(2400)}],
            restrictions_answered=True, tools_answered=True, available_tool_ids=["stove", "pot"],
            store_id=store.id, no_repeat_days=3,
        )
        service = ProfileService(session)
        service.save_profile(profile)
        request = service.new_week_request("2026-W50", 700001)
        if home:
            request = request.model_copy(update={"on_hand": [OnHandItem(
                ingredient_id=ingredient.id, enough=True, confirmed_for_qty=None, unit="g",
            )]})
        service.save_week_request(request)
    return "2026-W50", ingredient.id


def preview_id(response: Any) -> int:
    assert response.status_code == 303, response.text
    return int(parse_qs(urlsplit(response.headers["location"]).query)["id"][0])


def test_first_setup_explicit_answers_and_optimistic_profile(client: TestClient) -> None:
    assert post(client, "/catalog/seed-tools", {}).status_code == 303
    data = fields(client, "/setup", "/setup")
    data.update(member_id="anna", member_label="Анна", member_kcal="1800")
    assert post(client, "/setup", data).status_code == 400
    data.update(restrictions_answer="none", tools_answer="specified", available_tool_ids=["stove", "pot"])
    assert post(client, "/setup", data).status_code == 303
    assert post(client, "/setup", data).status_code == 409
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert profile.members[0].label == "Анна"
        assert profile.members[0].kcal_target == Decimal(1800)
        assert profile.restrictions_answered and profile.tools_answered


def test_menu_product_steps_keep_exclusions_and_skip_keeps_desired(client: TestClient) -> None:
    week, ingredient_id = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        fish = [catalog.add_ingredient(Ingredient(
            id=0, name=name, unit="g", composition_reviewed=True, department="рыба",
        )).id for name in ("Треска", "Лосось")]
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    assert not any(name.startswith("member_") for name in data)
    data.update(menu_excluded_ingredient_ids=[str(value) for value in fish], action="next")
    response = post(client, f"/survey/{week}", data)
    assert response.headers["location"] == f"/survey?week={week}&step=2"
    assert post(client, f"/survey/{week}", data).status_code == 409
    data = fields(client, response.headers["location"], f"/survey/{week}")
    data.update(desired_ingredient_ids=str(ingredient_id), action="next")
    assert post(client, f"/survey/{week}", data).headers["location"].endswith("&step=3")
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data["action"] = "back"
    assert post(client, f"/survey/{week}", data).headers["location"].endswith("&step=2")
    data = fields(client, f"/survey?week={week}&step=2", f"/survey/{week}")
    assert data["desired_ingredient_ids"] == str(ingredient_id)
    data["action"] = "skip"
    assert post(client, f"/survey/{week}", data).headers["location"].endswith("&step=3")
    # E2E-10: «Пропустить» не стирает ранее сохранённый выбор желательных продуктов.
    with session_scope(factory(client)) as session:
        skipped, _ = ProfileService(session).get_week_request(week)
        assert skipped.desired_ingredient_ids == [ingredient_id]
    reader = FormReader(f"/survey/{week}")
    reader.feed(client.get(f"/survey?week={week}").text)
    assert reader.groups[("menu_excluded_ingredient_ids", "fish")]["aria-pressed"] == "true"
    assert set(reader.fields["menu_excluded_ingredient_ids"]) == {str(value) for value in fish}
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data["action"] = "generate"
    draft_id = preview_id(post(client, f"/survey/{week}", data))
    with session_scope(factory(client)) as session:
        document = PlannerService(session).get_document(draft_id)
        assert document.request_snapshot.menu_excluded_ingredient_ids == fish
        assert document.request_snapshot.desired_ingredient_ids == [ingredient_id]
        assert set(document.excluded_ingredients) == set(fish)
        assert document.request_snapshot.budget_kopecks is None
        assert document.price_snapshot is None and document.quote is None
        assert len(document.entries) == 21


@pytest.mark.parametrize("cooking_minutes", [None, 1440])
def test_profile_survey_and_full_week_without_cooking_limits(
    client: TestClient, cooking_minutes: int | None,
) -> None:
    week, _ = seed_synthetic(client, cooking_minutes=cooking_minutes)
    retired_fields = {
        "total_weekday", "total_weekend", "active_weekday", "active_weekend",
        "max_total_min_per_cook", "max_active_min_per_day",
    }
    profile_data = fields(client, "/setup", "/setup")
    assert retired_fields.isdisjoint(profile_data)
    profile_data["member_label"] = ["Анна", "Борис"]
    assert post(client, "/setup", profile_data).status_code == 303
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None
        assert [member.label for member in profile.members] == ["Анна", "Борис"]
    survey_data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    assert retired_fields.isdisjoint(survey_data)
    survey_data["action"] = "save"
    assert post(client, f"/survey/{week}", survey_data).status_code == 303
    with session_scope(factory(client)) as session:
        saved = ProfileService(session).get_week_request(week)
        assert saved is not None and saved[0].budget_kopecks is None
    survey_data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    assert retired_fields.isdisjoint(survey_data)
    survey_data["action"] = "generate"
    draft_id = preview_id(post(client, f"/survey/{week}", survey_data))
    with session_scope(factory(client)) as session:
        draft = PlannerService(session).get_document(draft_id)
        assert isinstance(draft, MenuDraft)
        assert {(entry.day, entry.meal) for entry in draft.entries if entry.recipe_id is not None} == {
            (day, meal) for day in range(7) for meal in MEALS
        }
        assert all(entry.total_min == cooking_minutes for entry in draft.entries)
    preview = client.get(f"/preview?id={draft_id}")
    assert preview.status_code == 200
    assert "None мин" not in preview.text


def test_generation_loader_forms_and_survey_generate_action(client: TestClient) -> None:
    """Формы /candidates и шага 3 /survey помечены для оверлея; action=generate доходит до сервера."""
    week, _ = seed_synthetic(client)
    candidates = client.get(f"/candidates?week={week}")
    assert candidates.status_code == 200
    assert '<form method="post" action="/generate" data-generating-form>' in candidates.text
    assert "data-generating-submit" in candidates.text

    step1 = client.get(f"/survey?week={week}&step=1").text
    assert "data-generating-form" not in step1
    step3 = client.get(f"/survey?week={week}&step=3").text
    assert f'<form method="post" action="/survey/{week}" data-generating-form>' in step3
    assert '<button name="action" value="generate" data-generating-submit>Рассчитать меню</button>' in step3

    survey_data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    survey_data["action"] = "generate"
    response = post(client, f"/survey/{week}", survey_data)
    draft_id = preview_id(response)
    with session_scope(factory(client)) as session:
        assert isinstance(PlannerService(session).get_document(draft_id), MenuDraft)


def test_store_manual_price_mapping_and_no_implicit_selection(client: TestClient) -> None:
    ingredient = Ingredient(
        id=0, name="Synthetic рис", unit="g", department="бакалея", composition_reviewed=True,
    )
    assert post(client, "/catalog/ingredient", {"document": ingredient.model_dump_json()}).status_code == 303
    for number in ("1", "2"):
        store = StoreContext(id=0, chain="lenta", external_store_id=number, address=f"Адрес {number}",
                             channel="lo", resolution_source="manual", resolved_at=datetime.now(UTC))
        assert post(client, "/stores/manual", {"document": store.model_dump_json()}).status_code == 303
    response = client.get("/stores")
    assert "Адрес 1" in response.text and "Адрес 2" in response.text and "неизвестно" in response.text
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None
    assert post(client, "/stores/select", {"store_id": "2", "version": "0"}).status_code == 303
    product = StoreProduct(sku="rice", name="Synthetic рис 500 г", unit="g", sale_kind="pack",
                           pack_qty=Decimal(500), composition_reviewed=True)
    assert post(client, "/prices/manual", {"store_id": "2", "product": product.model_dump_json(),
                "price_kopecks": "12345", "ingredient_id": "1", "confirm_mapping": "on",
                "loyalty_applicable": "on", "conditions": "По карте"}).status_code == 303
    with session_scope(factory(client)) as session:
        profile = ProfileService(session).get_profile()
        assert profile is not None and profile.store_id == 2
        snapshot = PricesService(session).build_snapshot(2, datetime.now(UTC).date(), True)
        assert snapshot.mappings[0].status == "confirmed"
        assert snapshot.observations[0].price_kopecks == 12345
        assert snapshot.observations[0].product_snapshot == product
    assert "123.45" in client.get("/prices?store_id=2").text
    assert post(client, "/stores/select", {"store_id": "1", "version": "0"}).status_code == 409


def test_real_generation_persisted_preview_accept_shopping_and_pdf(client: TestClient) -> None:
    week, ingredient_id = seed_synthetic(client)
    data = fields(client, f"/candidates?week={week}", "/generate")
    candidates = client.get(f"/candidates?week={week}")
    assert candidates.status_code == 200
    assert "Доступные рецепты" in candidates.text
    assert "Промойте крупу и залейте водой из таблицы ингредиентов." in candidates.text
    assert "Базовый рецепт: 4\u00a0порции" in candidates.text
    assert "Synthetic крупа — 200\u00a0г" in candidates.text
    draft_id = preview_id(post(client, "/generate", data))
    with session_scope(factory(client)) as session:
        assert isinstance(PlannerService(session).get_document(draft_id), MenuDraft)
        assert PlannerService(session).get_active_plan(week) is None
        saved = PlannerService(session).get_document(draft_id)
        expected_steps = {step for snapshot in saved.recipe_snapshots for step in snapshot.recipe.steps}
        expected_sources = {snapshot.recipe.source.url for snapshot in saved.recipe_snapshots}
    preview = client.get(f"/preview?id={draft_id}")
    assert preview.status_code == 200
    assert "Анна" in preview.text and "Борис" in preview.text
    assert "Ингредиенты и пошаговый рецепт" in preview.text
    assert all(step in preview.text for step in expected_steps)
    assert all(f'href="{url}"' in preview.text for url in expected_sources)
    accepted_id = preview_id(post(client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept")))
    accepted = client.get(f"/plan?id={accepted_id}")
    assert accepted.status_code == 200
    assert "Количество продуктов рассчитано по меню" in accepted.text
    assert "Стоимость продуктов" not in accepted.text and "Покупка:" not in accepted.text
    assert all(step in accepted.text for step in expected_steps)
    assert all(f'href="{url}"' in accepted.text for url in expected_sources)
    with session_scope(factory(client)) as session:
        plan = PlannerService(session).get_document(accepted_id)
        assert isinstance(plan, MenuPlan)
        # Новое меню без магазина и цен: количества есть, котировки нет.
        assert plan.price_snapshot is None and plan.basket_quote is None
        assert plan.shopping_list is not None
        quantities = [pages.quantity(item.quantity, item.unit) for item in plan.shopping_list.items]
        assert quantities
    shopping = client.get(f"/shopping?id={accepted_id}")
    assert shopping.status_code == 200
    assert all(quantity in shopping.text for quantity in quantities)
    assert "Итого" not in shopping.text and "Магазин:" not in shopping.text
    assert "Снимок цен" not in shopping.text and "₽" not in shopping.text
    assert post(client, "/shopping/check", {"plan_id": str(accepted_id), "ingredient_id": str(ingredient_id),
                "previous": "0", "bought": "on"}).status_code == 303
    assert post(client, "/shopping/check", {"plan_id": str(accepted_id), "ingredient_id": str(ingredient_id),
                "previous": "0", "bought": "on"}).status_code == 409
    with session_scope(factory(client)) as session:
        assert PlannerService(session).shopping_checks(accepted_id)[ingredient_id]
    pdf = client.get(f"/pdf?id={accepted_id}")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-")


@pytest.mark.parametrize("page", ["preview", "plan"])
def test_historical_demo_recipes_warn_instead_of_showing_placeholder_steps(
    client: TestClient, page: str,
) -> None:
    week, _ = seed_synthetic(client)
    document_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    if page == "plan":
        document_id = preview_id(post(
            client, "/accept", fields(client, f"/preview?id={document_id}", "/accept"),
        ))
    placeholders = ["Подготовьте ингредиенты из таблицы", "Готовьте до готовности по рецептуре"]
    with session_scope(factory(client)) as session:
        document = PlannerService(session).get_document(document_id)
        for snapshot in document.recipe_snapshots:
            snapshot.recipe.source.source_id = f"demo-{snapshot.recipe.id}"
            snapshot.recipe.steps = placeholders
        row = session.get(PlanRow, document_id)
        assert row is not None
        original_json = document.model_dump_json()
        row.snapshot_json = original_json
    response = client.get(f"/{page}?id={document_id}")
    assert response.status_code == 200
    assert "демонстрацион" in response.text
    assert "не для готовки" in response.text or "Не используйте его для готовки" in response.text
    assert "новое меню из реальных рецептов" in response.text
    assert all(step not in response.text for step in placeholders)
    assert "Заполнено 0 из 21" in response.text
    with session_scope(factory(client)) as session:
        row = session.get(PlanRow, document_id)
        assert row is not None and row.snapshot_json == original_json


def test_home_confirmation_keeps_saved_entries(client: TestClient) -> None:
    week, _ = seed_synthetic(client, home=True)
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    with session_scope(factory(client)) as session:
        before = PlannerService(session).get_document(draft_id)
        assert isinstance(before, MenuDraft)
        entries = [entry.model_dump() for entry in before.entries]
    data = fields(client, f"/preview?id={draft_id}", "/confirm-home")
    preview_html = client.get(f"/preview?id={draft_id}").text
    home_section = preview_html.split('id="home-requirements"', 1)[1].split("</section>", 1)[0]
    assert "Synthetic крупа" in home_section
    confirmed_id = preview_id(post(client, "/confirm-home", data))
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        after = service.get_document(confirmed_id)
        assert [entry.model_dump() for entry in after.entries] == entries
        result = service.get_result(confirmed_id)
        assert result.status == "ready", result.reasons
        # Подтверждение дома не создаёт котировку: цена и корзина отсутствуют.
        assert result.plan is not None
        assert result.plan.price_snapshot is None and result.plan.basket_quote is None
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={confirmed_id}", "/accept"),
    ))
    shopping = client.get(f"/shopping?id={accepted_id}")
    assert shopping.status_code == 200
    home_section = shopping.text.split('id="home-items"', 1)[1].split("</section>", 1)[0]
    assert "Synthetic крупа" in home_section


def test_stale_preview_cannot_replace_current_request(client: TestClient) -> None:
    week, _ = seed_synthetic(client)
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accept_form = fields(client, f"/preview?id={draft_id}", "/accept")
    survey = fields(client, f"/survey?week={week}", f"/survey/{week}")
    survey["budget_rub"] = "7000.02"
    assert post(client, f"/survey/{week}", survey).status_code == 303
    assert post(client, "/accept", accept_form).status_code in (400, 409)
    with session_scope(factory(client)) as session:
        assert PlannerService(session).get_active_plan(week) is None


def test_manual_draft_and_invalid_replacement_leave_active_plan(client: TestClient) -> None:
    week, _ = seed_synthetic(client)
    draft_id = preview_id(post(client, "/draft/new", {"week": week, "version": "1"}))
    preview = client.get(f"/preview?id={draft_id}")
    assert preview.status_code == 200
    replacement = fields(client, f"/preview?id={draft_id}", "/replace")
    replacement.update(servings_anna="1.25", servings_boris="1.75")
    replaced_id = preview_id(post(client, "/replace", replacement))
    with session_scope(factory(client)) as session:
        document = PlannerService(session).get_document(replaced_id)
        assert document.entries[0].recipe_id is not None
        assert sum(entry.recipe_id is not None for entry in document.entries) == 1
        assert PlannerService(session).get_active_plan(week) is None
    assert post(client, "/accept", {"plan_id": str(replaced_id), "version": "1"}).status_code == 409


def test_local_host_origin_csrf_and_offline_assets(client: TestClient) -> None:
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    assert client.get("/", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/week", content="week_key=2026-W50&budget_rub=1",
                       headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 403
    assert post(client, "/week", {"csrf_token": "wrong", "week_key": "2026-W50",
                                 "budget_rub": "1"}).status_code == 403
    assert client.get("/static/htmx.min.js").status_code == 200
    assert "https://unpkg.com" not in client.get("/").text
    remote = TestClient(main.app, base_url="http://localhost", client=("192.0.2.1", 1234))
    try:
        assert remote.get("/health").status_code == 403
    finally:
        remote.close()


def test_lan_access_allows_only_private_network_clients_and_hosts() -> None:
    lan_app = FastAPI()
    lan_app.state.settings = Settings(values={**DEFAULTS, "lan_access": True})
    lan_app.add_middleware(LocalOnlyMiddleware)

    @lan_app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    with TestClient(lan_app, base_url="http://192.168.3.198:8000",
                    client=("192.168.3.50", 54321)) as phone:
        assert phone.get("/health").status_code == 200
        origin = {"Origin": "http://192.168.3.198:8000"}
        assert phone.get("/health", headers=origin).status_code == 200
        assert phone.get("/health", headers={"Origin": "http://evil.example"}).status_code == 403
        assert phone.get("/health", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    with TestClient(lan_app, base_url="http://192.168.3.198:8000",
                    client=("8.8.8.8", 54321)) as remote:
        assert remote.get("/health").status_code == 403
    with TestClient(lan_app, base_url="http://public.example:8000",
                    client=("192.168.3.50", 54321)) as bad_host:
        assert bad_host.get("/health").status_code == 400


def test_catalog_stale_edit_does_not_overwrite(client: TestClient) -> None:
    seed_synthetic(client)
    with session_scope(factory(client)) as session:
        ingredient = CatalogService(session).list_ingredients()[0]
    old_hash = pages.fingerprint(ingredient.model_dump_json())
    updated = ingredient.model_copy(update={"name": "Новое имя"})
    data: Fields = {"document": updated.model_dump_json(), "expected": old_hash}
    assert post(client, "/catalog/ingredient", data).status_code == 303
    assert post(client, "/catalog/ingredient", data).status_code == 409
    with session_scope(factory(client)) as session:
        assert CatalogService(session).list_ingredients()[0].name == "Новое имя"
        assert session.scalar(select(PlanRow)) is None


def test_full_manual_selection_reaches_ready_without_search(client: TestClient) -> None:
    week, _ = seed_synthetic(client)
    draft_id = preview_id(post(client, "/draft/new", {"week": week, "version": "1"}))
    for day in range(7):
        for offset, meal in enumerate(MEALS):
            recipe_id = offset * 3 + day % 3 + 1
            draft_id = preview_id(post(client, "/replace", {
                "plan_id": str(draft_id), "version": "1", "day": str(day), "meal": meal,
                "recipe_id": str(recipe_id), "servings_anna": "1.25",
                "servings_boris": "1.75" if meal == "obed" else "1.5",
            }))
    with session_scope(factory(client)) as session:
        result = PlannerService(session).get_result(draft_id)
        assert result.status == "ready", result.reasons
        assert result.plan is not None and len(result.plan.entries) == 21
    accepted_id = preview_id(post(client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept")))
    assert client.get(f"/plan?id={accepted_id}").status_code == 200


def test_stale_preview_and_invalid_replacement_preserve_accepted_plan(client: TestClient) -> None:
    week, _ = seed_synthetic(client)
    first = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    second = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accepted_id = preview_id(post(client, "/accept", fields(client, f"/preview?id={second}", "/accept")))
    assert post(client, "/accept", {"plan_id": str(first), "version": "1"}).status_code == 409
    invalid = post(client, "/replace", {
        "plan_id": str(accepted_id), "version": "1", "day": "0", "meal": "zavtrak", "recipe_id": "1",
        "servings_anna": "1000", "servings_boris": "1000",
    })
    assert invalid.status_code == 400
    with session_scope(factory(client)) as session:
        active = session.scalar(select(PlanRow).where(PlanRow.is_active == 1))
        assert active is not None and active.id == accepted_id


def test_store_find_offline_protocol_requires_explicit_selection(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if payload["method"] == "initialize":
            result: dict[str, Any] = {"serverInfo": {"name": "synthetic"}}
        else:
            assert payload["params"]["arguments"] == {"address": "Synthetic поиск"}
            hubs = [
                {"aliasId": "11", "address": "Synthetic первый", "format": "super"},
                {"aliasId": "22", "address": "Synthetic второй", "format": "hyper"},
                {"aliasId": "33", "address": "Не продуктовый", "format": "zoo"},
            ]
            result = {"content": [{"type": "text", "text": json.dumps({"data": {"hubs": hubs}})}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})

    def mcp_client(*, endpoint: str) -> LentaMcpClient:
        return LentaMcpClient(endpoint=endpoint, transport=httpx.MockTransport(handle))

    monkeypatch.setattr(pages, "LentaMcpClient", mcp_client)
    assert post(client, "/stores/find", {"address": "Synthetic поиск"}).status_code == 303
    response = client.get("/stores")
    assert "Synthetic первый" in response.text and "Synthetic второй" in response.text
    assert "Не продуктовый" not in response.text
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_profile() is None


def test_web_price_refresh_persists_observation_and_finished_job(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.interfaces import PriceSource
    from app.services.prices import refresh as refresh_backend
    from app.web.routes import prices_refresh

    seed_synthetic(client)
    with session_scope(factory(client)) as session:
        row = session.scalar(select(PriceObservationRow))
        assert row is not None
        original = PriceObservation.model_validate_json(row.document_json)

    class UpdatedSource:
        async def observe(
            self, store: StoreContext, product: StoreProduct, loyalty: bool,
        ) -> PriceObservation:
            return original.model_copy(update={
                "store_id": store.id, "sku": product.sku, "product_snapshot": product,
                "price_kopecks": 22222, "source": "mcp", "price_kind": "regular",
                "idempotency_key": "web-refresh-observation", "observed_at": datetime.now(UTC),
            })

    async def refresh(
        factory: sessionmaker[Session], store_id: int,
    ) -> refresh_backend.RefreshReport:
        return await refresh_backend.refresh_store(factory, store_id, cast(PriceSource, UpdatedSource()))

    monkeypatch.setattr(prices_refresh, "refresh_store", refresh)
    response = post(client, "/prices/update", fields(
        client, f"/prices?store_id={original.store_id}", "/prices/update",
    ))
    assert response.status_code == 200
    with session_scope(factory(client)) as session:
        stored = session.scalar(select(PriceObservationRow).where(
            PriceObservationRow.idempotency_key == "web-refresh-observation",
        ))
        assert stored is not None
        observation = PriceObservation.model_validate_json(stored.document_json)
        assert observation.price_kopecks == 22222 and observation.source == "mcp"
        job = session.scalar(select(JobLogRow).where(JobLogRow.job == f"prices_refresh:{original.store_id}"))
        assert job is not None and job.status == "ok" and job.finished_at is not None


@pytest.mark.parametrize("duration", ["28", "29", "30", "0", "8"])
def test_menu_rejects_unsupported_period_without_saving(client: TestClient, duration: str) -> None:
    week, _ = seed_synthetic(client)
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data.update(action="generate", duration_days=duration)
    assert post(client, f"/survey/{week}", data).status_code == 400
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_week_request(week)[1] == 1
        assert session.scalar(select(PlanRow)) is None


def test_menu_period_change_preserves_existing_destination(client: TestClient) -> None:
    week, ingredient_id = seed_synthetic(client)
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    data.update(menu_excluded_ingredient_ids=str(ingredient_id), action="next")
    assert post(client, f"/survey/{week}", data).status_code == 303
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data.update(start_date="2026-12-14", action="save")
    assert post(client, f"/survey/{week}", data).headers["location"] == "/survey?week=2026-W51&step=3"
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        original = service.get_week_request(week)
        target = service.get_week_request("2026-W51")
        assert target[0].menu_excluded_ingredient_ids == [ingredient_id]
        assert target[0].shopping_date.isoformat() == "2026-12-13"
        assert target[0].budget_kopecks is None and target[0].on_hand == []
    assert post(client, f"/survey/{week}", data).status_code == 409
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        assert service.get_week_request(week) == original
        assert service.get_week_request("2026-W51") == target


def test_menu_ignores_submitted_budget_and_unknown_products_are_atomic(client: TestClient) -> None:
    week, _ = seed_synthetic(client)
    assert post(client, "/week", {"week_key": "2026-W51", "budget_rub": "NaN"}).status_code == 303
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    data.update(menu_excluded_ingredient_ids="99999")
    assert post(client, f"/survey/{week}", data).status_code == 400
    data.pop("menu_excluded_ingredient_ids")
    data.update(budget_rub="NaN", wishes_json="not-json", action="next")
    assert post(client, f"/survey/{week}", data).status_code == 303
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        assert service.get_week_request(week)[0].budget_kopecks is None
        assert service.get_week_request("2026-W51")[0].budget_kopecks is None


@pytest.mark.parametrize("filename", [
    "real_catalog.documents.json", "initial_breakfast.json", "initial_breakfast_extra.json",
    "initial_mains.json", "household-rte-sample.json",
])
def test_preference_groups_cover_seed_catalog_without_merging_ids(filename: str) -> None:
    path = Path(__file__).resolve().parents[1] / "data" / "seed" / filename
    ingredients = [
        Ingredient.model_validate(value)
        for value in json.loads(path.read_text(encoding="utf-8-sig"))["ingredients"]
    ]
    grouped = ingredient_groups(ingredients)
    assert grouped == ingredient_groups(list(reversed(ingredients)))
    assert sorted(item.id for group in grouped for item in group["ingredients"]) == sorted(
        item.id for item in ingredients
    )
    by_name = {item.name: group["id"] for group in grouped for item in group["ingredients"]}
    expected = {
        "Филе рыбы": "fish", "Лосось консервированный (слить жидкость)": "fish",
        "Хек тихоокеанский, филе промышленного изготовления": "fish",
        "Говядина (покромка, лопаточная часть, грудинка)": "meat",
        "Куриная грудка готовая без кожи": "meat", "Яйца": "eggs",
        "Масло сливочное": "dairy", "Яблоки свежие": "fruit",
        "Капуста белокочанная": "vegetables", "Крупа манная": "grains",
        "Сухари панировочные": "bread", "Чечевица сухая": "legumes",
        "Миндаль нарезанный лепестками": "nuts", "Мускатный орех молотый": "other",
    }
    for name in expected.keys() & by_name.keys():
        assert by_name[name] == expected[name]


def test_preference_groups_match_whole_food_names_not_substrings() -> None:
    names = ("Молочный шоколад", "Мускатный орех молотый", "Филе рыбы", "Яйца")
    ingredients = [
        Ingredient(id=index, name=name, unit="g", department="прочее")
        for index, name in enumerate(names, 1)
    ]
    grouped = ingredient_groups(ingredients)
    by_id = {item.id: group["id"] for group in grouped for item in group["ingredients"]}
    assert by_id == {1: "other", 2: "other", 3: "fish", 4: "eggs"}


def test_survey_generation_without_store_or_prices(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    week, _ = seed_synthetic(client)
    # В настройках семьи больше нет выбора магазина: убираем сохранённую точку
    # ценового инструмента напрямую, чтобы основной поток шёл без магазина.
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        profile = service.get_profile()
        assert profile is not None
        service.save_profile(
            profile.model_copy(update={"store_id": None}),
            expected_version=service.get_profile_version(),
        )

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Основной сценарий не должен обращаться к ценам")

    monkeypatch.setattr(PricesService, "build_snapshot", forbidden)
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data["action"] = "generate"
    draft_id = preview_id(post(client, f"/survey/{week}", data))
    with session_scope(factory(client)) as session:
        document = PlannerService(session).get_document(draft_id)
        assert document.request_snapshot.store_id is None
        assert document.request_snapshot.budget_kopecks is None
        assert document.price_snapshot is None and document.quote is None
        assert len(document.entries) == 21


def test_repeated_week_creation_preserves_saved_answers_and_version(client: TestClient) -> None:
    week, _ = seed_synthetic(client)
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    data["action"] = "save"
    assert post(client, f"/survey/{week}", data).status_code == 303
    with session_scope(factory(client)) as session:
        original = ProfileService(session).get_week_request(week)
        assert original is not None and original[1] == 2
    for budget in ("1.00", "99999.99"):
        response = post(client, "/week", {"week_key": week, "budget_rub": budget})
        assert response.status_code == 303
        assert response.headers["location"] == f"/survey?week={week}"
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_week_request(week) == original
        assert session.scalar(select(PlanRow)) is None


def test_double_submit_new_week_creates_one_unchanged_request(client: TestClient) -> None:
    seed_synthetic(client)
    data: Fields = {"week_key": "2026-W51", "budget_rub": "1234.56"}
    for _ in range(2):
        response = post(client, "/week", data)
        assert response.status_code == 303
        assert response.headers["location"] == "/survey?week=2026-W51"
    with session_scope(factory(client)) as session:
        saved = ProfileService(session).get_week_request("2026-W51")
        assert saved is not None and saved[1] == 1
        assert saved[0].budget_kopecks is None
        assert session.scalar(select(PlanRow)) is None


@pytest.mark.parametrize("empty_profile", [False, True])
def test_navigation_without_family_returns_setup_without_mutations(
    client: TestClient, empty_profile: bool,
) -> None:
    if empty_profile:
        with session_scope(factory(client)) as session:
            ProfileService(session).save_profile(FamilyProfile())
    response = post(client, "/week", {"week_key": "2026-W51", "budget_rub": "1000"})
    assert response.status_code == 303 and response.headers["location"] == "/setup"
    for page in ("survey", "candidates", "plan", "shopping"):
        for query in ("", "?week=2026-W51"):
            response = client.get(f"/{page}{query}", follow_redirects=False)
            assert response.status_code == 303 and response.headers["location"] == "/setup"
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_week_request("2026-W51") is None
        assert session.scalar(select(PlanRow)) is None


def test_missing_survey_returns_selected_week_start_without_creating_data(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_synthetic(client)
    week = "2026-W51"
    monkeypatch.setattr(pages, "_week", lambda: week)
    for page in ("survey", "candidates", "plan", "shopping"):
        for query in ("", f"?week={week}"):
            response = client.get(f"/{page}{query}", follow_redirects=False)
            assert response.status_code == 303
            assert response.headers["location"] == f"/?week={week}#new-calculation"
            start = client.get(response.headers["location"])
            assert start.status_code == 200
            reader = FormReader("/week")
            reader.feed(start.text)
            assert reader.fields["week_key"] == [week]
    with session_scope(factory(client)) as session:
        assert ProfileService(session).get_week_request(week) is None
        assert session.scalar(select(PlanRow)) is None


def test_weekless_survey_navigation_returns_start_even_with_saved_request(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    week, _ = seed_synthetic(client)
    monkeypatch.setattr(pages, "_week", lambda: week)
    for page in ("survey", "candidates"):
        response = client.get(f"/{page}", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == f"/?week={week}#new-calculation"


def test_menu_navigation_uses_only_current_draft_then_saved_survey(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    week, _ = seed_synthetic(client)
    monkeypatch.setattr(pages, "_week", lambda: week)
    for page in ("plan", "shopping"):
        response = client.get(f"/{page}?week={week}", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == f"/survey?week={week}"
    draft_id = preview_id(post(client, "/draft/new", {"week": week, "version": "1"}))
    for page in ("plan", "shopping"):
        for query in ("", f"?week={week}", f"?id={draft_id}"):
            response = client.get(f"/{page}{query}", follow_redirects=False)
            assert response.status_code == 303
            assert response.headers["location"] == f"/preview?id={draft_id}"
            assert client.get(response.headers["location"]).status_code == 200
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    data["budget_rub"] = "7000.02"
    assert post(client, f"/survey/{week}", data).status_code == 303
    for page in ("plan", "shopping"):
        response = client.get(f"/{page}?week={week}", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == f"/survey?week={week}"
    with session_scope(factory(client)) as session:
        rows = list(session.scalars(select(PlanRow)))
        assert len(rows) == 1 and rows[0].id == draft_id and rows[0].state == "draft"
        assert PlannerService(session).get_active_plan(week) is None


def test_recalculation_keeps_accepted_menu_until_accept_and_preserves_history(
    client: TestClient,
) -> None:
    week, _ = seed_synthetic(client)
    first_draft = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={first_draft}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        original = service.get_document(accepted_id)
        original_revision = service.get_metadata(accepted_id)["revision"]
    reopened = post(client, "/week", {"week_key": week})
    assert reopened.status_code == 303 and reopened.headers["location"] == f"/survey?week={week}"
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data["action"] = "generate"
    second_draft = preview_id(post(client, f"/survey/{week}", data))
    # Анкета после сохранения шага 3 уже новой версии: следующая генерация
    # должна идти от актуального номера, без ложного конфликта.
    with session_scope(factory(client)) as session:
        current_version = ProfileService(session).get_week_request(week)[1]
    third_draft = preview_id(post(
        client, "/generate", {"week": week, "version": str(current_version)},
    ))
    assert len({first_draft, accepted_id, second_draft, third_draft}) == 4
    for page in ("plan", "shopping"):
        current = client.get(f"/{page}?week={week}", follow_redirects=False)
        assert current.status_code == 200
        # Принятое меню показывается без цен и бюджета, пока не принят новый вариант.
        assert "Количество" in current.text
        assert "Покупка:" not in current.text and "Итого" not in current.text
        assert "Магазин:" not in current.text
        draft = client.get(f"/{page}?id={third_draft}", follow_redirects=False)
        assert draft.status_code == 303
        assert draft.headers["location"] == f"/preview?id={third_draft}"
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        assert service.get_active_plan(week) == original
        assert service.get_metadata(second_draft)["state"] == "draft"
        assert service.get_metadata(third_draft)["state"] == "draft"
        assert service.get_document(accepted_id) == original
    new_accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={third_draft}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        active = service.get_active_plan(week)
        assert active is not None and active.request_snapshot.budget_kopecks is None
        assert active.basket_quote is None and active.price_snapshot is None
        assert service.get_document(accepted_id) == original
        assert service.get_metadata(accepted_id)["state"] == "superseded"
        assert service.get_metadata(new_accepted_id)["state"] == "accepted"
        new_revision = service.get_metadata(new_accepted_id)["revision"]
    for page in ("plan", "shopping"):
        old = client.get(f"/{page}?id={accepted_id}", follow_redirects=False)
        new = client.get(f"/{page}?week={week}", follow_redirects=False)
        assert old.status_code == new.status_code == 200
        assert "Synthetic крупа" in new.text
        assert "Количество" in old.text and "Количество" in new.text
    # Служебная диагностика ревизий и история снимков в интерфейс не выводятся:
    # у архива остаётся полезная пометка, у активного плана номера ревизий нет.
    old_body = client.get(f"/plan?id={accepted_id}").text
    new_body = client.get(f"/plan?week={week}").text
    assert f"Ревизия {original_revision} сохранена в истории" in old_body
    assert f"Ревизия {new_revision}" not in old_body
    assert f"Ревизия {new_revision}" not in new_body
    assert "История снимков" not in old_body and "История снимков" not in new_body
    assert original_revision != new_revision


def _accept_synthetic_plan(client: TestClient, week: str) -> int:
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    return preview_id(post(
        client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept"),
    ))


def test_history_offers_accepted_menu_only_for_periods_with_active_plan(client: TestClient) -> None:
    """E2E-13: «Принятое меню» — только когда есть принятый план недели."""
    week, _ = seed_synthetic(client)
    assert post(client, "/week", {"week_key": "2032-W05"}).status_code == 303
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    # Черновик без активного плана: ссылка «Принятое меню» вела бы в анкету.
    history = client.get("/?week=2032-W05")
    assert history.status_code == 200
    history_list = history.text.split('id="saved-weeks"', 1)[1].split("</section>", 1)[0]
    assert "Принятое меню" not in history_list
    assert "Анкета" in history_list
    assert f'href="/preview?week={week}"' in history_list
    assert client.get("/plan?week=2032-W05", follow_redirects=False).status_code == 303

    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        assert PlannerService(session).get_metadata(accepted_id)["state"] == "accepted"
    history = client.get(f"/?week={week}")
    assert history.status_code == 200
    assert "Принятое меню" in history.text and f"/plan?id={accepted_id}" in history.text
    history_list = history.text.split('id="saved-weeks"', 1)[1].split("</section>", 1)[0]
    assert f'href="/plan?week={week}"' not in history_list
    # Ссылка из истории открывает именно принятое меню, а не анкету.
    assert f'href="/plan?id={accepted_id}">Принятое меню</a>' in history_list
    page = client.get(f"/plan?id={accepted_id}", follow_redirects=False)
    assert page.status_code == 200 and "Меню принято" in page.text


def test_superseded_plan_and_stale_draft_open_read_only_without_conflict(
    client: TestClient,
) -> None:
    """E2E-06: архивная ревизия и устаревший черновик — только чтение, без 409."""
    week, _ = seed_synthetic(client)
    first = _accept_synthetic_plan(client, week)
    reopened = post(client, "/week", {"week_key": week})
    assert reopened.status_code == 303
    survey = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    survey["action"] = "generate"
    stale_draft = preview_id(post(client, f"/survey/{week}", survey))
    with session_scope(factory(client)) as session:
        current_version = ProfileService(session).get_week_request(week)[1]
        stale_revision = PlannerService(session).get_metadata(stale_draft)["revision"]
    fresh_draft = preview_id(post(client, "/generate", {"week": week, "version": str(current_version)}))
    current = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={fresh_draft}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        planner = PlannerService(session)
        assert planner.get_metadata(first)["state"] == "superseded"
        active_revision = planner.get_metadata(current)["revision"]
        assert active_revision > stale_revision

    # Устаревший черновик раньше отдавал 409 «устаревшая ревизия…».
    stale_preview = client.get(f"/preview?id={stale_draft}", follow_redirects=False)
    assert stale_preview.status_code == 200
    assert "Черновик устарел" in stale_preview.text and "только для чтения" in stale_preview.text
    assert 'action="/accept"' not in stale_preview.text
    assert '<form method="post" action="/replace"' not in stale_preview.text
    assert 'action="/generate"' not in stale_preview.text
    # Черновик с ревизией ниже принятой тоже не пересчитывается: только чтение.
    fresh_preview = client.get(f"/preview?id={fresh_draft}", follow_redirects=False)
    assert fresh_preview.status_code == 200 and "только для чтения" in fresh_preview.text

    archive = client.get(f"/plan?id={first}", follow_redirects=False)
    assert archive.status_code == 200
    assert "Заменено ревизией" in archive.text and f"Заменено ревизией {active_revision}" in archive.text
    assert "Меню принято" not in archive.text
    assert 'action="/replace"' not in archive.text and "<summary>Заменить блюдо</summary>" not in archive.text
    assert "PDF архивной ревизии" in archive.text
    assert "PDF архивной ревизии" not in client.get(f"/plan?id={current}").text
    assert f'href="/plan?id={current}"' not in archive.text

    active = client.get(f"/plan?id={current}", follow_redirects=False)
    assert active.status_code == 200
    assert "Меню принято" in active.text and 'action="/replace"' in active.text
    assert "PDF архивной ревизии" not in active.text and "Заменено ревизией" not in active.text
    assert "История снимков" not in active.text and "Черновик устарел" not in active.text


@pytest.mark.parametrize("path,title", [
    ("/unknown-route", "Не найдено"),
    ("/plan?id=999", "Не найдено"),
])
def test_error_page_shows_http_title_and_hides_technical_ids(
    client: TestClient, path: str, title: str,
) -> None:
    """E2E-15: 404 — «Не найдено», id плана в текст для пользователя не попадает."""
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert f"<h1>{title}</h1>" in response.text
    assert "Не удалось выполнить действие" not in response.text
    assert "план id=" not in response.text and "id=999" not in response.text


def test_forbidden_middleware_answers_with_html_page(client: TestClient) -> None:
    """E2E-15: 403 middleware — вёрстка error.html, а не голый текст."""
    response = client.get("/", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert response.headers["content-type"].startswith("text/html")
    assert "<h1>Доступ запрещён</h1>" in response.text
    assert 'href="/start"' in response.text and 'href="/setup"' in response.text
    cross = client.get("/", headers={"Sec-Fetch-Site": "cross-site"})
    assert cross.status_code == 403 and cross.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("path", ["/unknown-route", "/plan?id=999", "/shopping?id=999", "/preview?id=999"])
def test_unknown_browser_pages_keep_html_404_with_recovery(client: TestClient, path: str) -> None:
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/html")
    assert 'href="/start"' in response.text and 'href="/setup"' in response.text


def test_stale_browser_form_keeps_html_409_and_saved_answers(client: TestClient) -> None:
    week, ingredient_id = seed_synthetic(client)
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    data["menu_excluded_ingredient_ids"] = str(ingredient_id)
    assert post(client, f"/survey/{week}", data).status_code == 303
    response = post(client, f"/survey/{week}", {**data, "menu_excluded_ingredient_ids": []})
    assert response.status_code == 409
    assert response.headers["content-type"].startswith("text/html")
    assert 'href="/start"' in response.text and 'href="/setup"' in response.text
    with session_scope(factory(client)) as session:
        saved = ProfileService(session).get_week_request(week)
        assert saved is not None and saved[1] == 2
        assert saved[0].menu_excluded_ingredient_ids == [ingredient_id]


@pytest.mark.parametrize("value", ["wrong", "<script>alert(1)</script>"])
def test_invalid_preview_id_keeps_html_400_without_injecting_input(client: TestClient, value: str) -> None:
    """P1-07: кривой id черновика — понятная 400 «Проверьте адрес страницы» без эха ввода."""
    response = client.get("/preview", params={"id": value}, follow_redirects=False)
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/html")
    assert 'href="/start"' in response.text and 'href="/setup"' in response.text
    if "<" in value:
        assert value not in response.text


def test_invalid_document_input_is_escaped_in_browser_error(client: TestClient) -> None:
    value = "<script>alert(1)</script>"
    response = post(client, "/stores/manual", {"document": json.dumps({"address": value})})
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/html")
    # Технические подробности разбора не попадают в UI (E2E-05): введённый текст не эхом.
    assert value not in response.text and "&lt;script&gt;" not in response.text
    assert "Не удалось выполнить действие" in response.text
    assert 'href="/start"' in response.text


def test_asset_update_bypasses_cached_previous_deployment(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    class AssetReader(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.urls: dict[str, str] = {}

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            attributes = dict(attrs)
            url = attributes.get("src" if tag == "script" else "href") if tag in {"script", "link"} else None
            if url:
                filename = Path(urlsplit(url).path).name
                if filename in {"forms.js", "styles.css"}:
                    self.urls[filename] = url

    def page_assets() -> dict[str, str]:
        response = client.get("/setup")
        assert response.status_code == 200
        reader = AssetReader()
        reader.feed(response.text)
        return reader.urls

    previous_urls = page_assets()
    assert previous_urls.keys() == {"forms.js", "styles.css"}
    browser_cache: dict[str, bytes] = {}
    static_dir = tmp_path / "deployed-static"
    static_dir.mkdir()
    static_src = Path(pages.__file__).resolve().parent.parent / "static"
    for name in ("feedback.js", "recipes.js"):
        (static_dir / name).write_bytes((static_src / name).read_bytes())
    updated_contents: dict[str, bytes] = {}
    for filename, url in previous_urls.items():
        response = client.get(url)
        assert response.status_code == 200
        assert parse_qs(urlsplit(url).query).get("v") == [hashlib.sha256(response.content).hexdigest()]
        browser_cache[url] = response.content
        browser_cache[urlsplit(url).path] = response.content
        target = static_dir / filename
        target.write_bytes(response.content)
        stamp = target.stat().st_mtime_ns
        updated = response.content[:-1] + (b" " if response.content[-1:] != b" " else b"\n")
        target.write_bytes(updated)
        os.utime(target, ns=(stamp, stamp))
        updated_contents[filename] = updated

    # A new server process computes this map once, even when file size and mtime did not change.
    monkeypatch.setitem(pages.templates.env.globals, "asset_url", pages._asset_urls(static_dir).__getitem__)
    current_urls = page_assets()
    assert current_urls.keys() == previous_urls.keys()
    assert page_assets() == current_urls
    asset_app = FastAPI()
    asset_app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    with TestClient(asset_app) as assets:
        for filename, url in current_urls.items():
            assert url != previous_urls[filename]
            if url not in browser_cache:
                response = assets.get(url)
                assert response.status_code == 200
                browser_cache[url] = response.content
            assert browser_cache[url] == updated_contents[filename]


def test_catalog_group_selection_add_remove_partial_and_independent_roundtrip(client: TestClient) -> None:
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        seed_dir = Path(__file__).resolve().parents[1] / "data" / "seed"
        known_names = {ingredient.name for ingredient in catalog.list_ingredients()}
        for filename in (
            "real_catalog.documents.json", "initial_breakfast.json", "initial_breakfast_extra.json",
            "initial_mains.json", "household-rte-sample.json",
        ):
            document = json.loads((seed_dir / filename).read_text(encoding="utf-8-sig"))
            for value in document["ingredients"]:
                ingredient = Ingredient.model_validate(value)
                if ingredient.name not in known_names:
                    catalog.add_ingredient(ingredient.model_copy(update={"id": 0}))
                    known_names.add(ingredient.name)
        service = ProfileService(session)
        service.save_profile(FamilyProfile(
            members=[{"id": "anna", "label": "Анна", "kcal_target": Decimal(1800)}],
            restrictions_answered=True, tools_answered=True,
        ))
        service.save_week_request(service.new_week_request("2026-W50", 700000))

    path = "/setup"
    action = "/setup"

    def read_form() -> FormReader:
        response = client.get(path)
        assert response.status_code == 200
        reader = FormReader(action)
        reader.feed(response.text)
        return reader

    def save_selection(excluded: list[str], dislikes: list[str]) -> FormReader:
        data = fields(client, path, action)
        data.update(restrictions_answer="specified", excluded_ingredient_ids=excluded, dislikes=dislikes)
        assert post(client, action, data).status_code == 303
        reader = read_form()
        assert sorted(reader.fields.get("excluded_ingredient_ids", [])) == sorted(excluded)
        assert sorted(reader.fields.get("dislikes", [])) == sorted(dislikes)
        assert reader.fields.get("allergen_exclusions") == [""]
        return reader

    reader = read_form()
    fish = (reader.groups[("excluded_ingredient_ids", "fish")]["data-ingredient-ids"] or "").split(",")
    meat = (reader.groups[("dislikes", "meat")]["data-ingredient-ids"] or "").split(",")
    reader = save_selection(fish, meat)
    assert reader.groups[("excluded_ingredient_ids", "fish")]["aria-pressed"] == "true"
    assert reader.groups[("dislikes", "fish")]["aria-pressed"] == "false"
    assert reader.groups[("excluded_ingredient_ids", "meat")]["aria-pressed"] == "false"
    assert reader.groups[("dislikes", "meat")]["aria-pressed"] == "true"

    reader = save_selection(fish[:1], meat)
    assert reader.groups[("excluded_ingredient_ids", "fish")]["aria-pressed"] == "mixed"
    assert reader.groups[("dislikes", "meat")]["aria-pressed"] == "true"
    reader = save_selection([], meat)
    assert reader.groups[("excluded_ingredient_ids", "fish")]["aria-pressed"] == "false"
    reader = save_selection(fish, [])
    assert reader.groups[("excluded_ingredient_ids", "fish")]["aria-pressed"] == "true"
    assert reader.groups[("dislikes", "meat")]["aria-pressed"] == "false"


def test_composition_explanation_counts_recipes_and_names_blocking_ingredients(client: TestClient) -> None:
    week, _ = seed_synthetic(client)
    blocked_titles = [f"Блюдо с непроверенным соусом {index + 1}" for index in range(52)]
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        ingredient = catalog.add_ingredient(Ingredient(
            id=0, name="Соус с неподтверждённым составом", unit="g", department="бакалея",
        ))
        template = catalog.list_recipes(status="approved")[0]
        for index, title in enumerate(blocked_titles):
            recipe = catalog.add_recipe(template.model_copy(update={
                "id": 0, "status": "needs_review", "title_ru": title,
                "source": SourceRef(name="manual", source_id=f"unreviewed-sauce-{index}"),
                "ingredients": [
                    RecipeIngredient(ingredient_id=ingredient.id, quantity=Decimal(100), unit="g"),
                ],
            }))
            catalog.approve_recipe(recipe.id)
        service = ProfileService(session)
        profile = service.get_profile()
        assert profile is not None
        service.save_profile(profile.model_copy(update={"allergen_exclusions": ["milk"]}))
    response = client.get(f"/candidates?week={week}")
    assert response.status_code == 200
    assert "Заблокированных рецептов: 52" in response.text
    assert "Соус с неподтверждённым составом" in response.text
    assert all(title in response.text for title in blocked_titles)
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        profile = service.get_profile()
        assert profile is not None
        service.save_profile(profile.model_copy(update={
            "allergen_exclusions": [], "dislikes": [ingredient.id],
        }))
    response = client.get(f"/candidates?week={week}")
    assert response.status_code == 200
    assert "Заблокированных рецептов:" not in response.text
    assert all(title in response.text for title in blocked_titles)


@pytest.mark.parametrize("legacy", [False, True])
def test_menu_selection_discards_hidden_legacy_wishes(client: TestClient, legacy: bool) -> None:
    from app.services.contracts import WishExclude, WishIngredientMin

    week, ingredient_id = seed_synthetic(client)
    old_wishes = [WishExclude(ingredient_id=ingredient_id),
                  WishIngredientMin(ingredient_group="рыба", times=1, meal="uzhin")]
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        current, version = service.get_week_request(week)
        current.wishes_freeform = "без крупа; непонятное пожелание"
        current.wishes = old_wishes
        current.manual_wishes = None if legacy else old_wishes[1:]
        current.unresolved_wishes = ["непонятное пожелание"]
        service.save_week_request(current, expected_version=version)
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    assert {"wishes_json", "wishes_freeform", "budget_rub"}.isdisjoint(data)
    data.update(wishes_json=json.dumps([wish.model_dump() for wish in old_wishes]),
                wishes_freeform="без крупа", action="next")
    assert post(client, f"/survey/{week}", data).status_code == 303
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data["action"] = "generate"
    draft_id = preview_id(post(client, f"/survey/{week}", data))
    with session_scope(factory(client)) as session:
        current = PlannerService(session).get_document(draft_id).request_snapshot
        assert current.wishes_freeform == "" and current.wishes == [] and current.manual_wishes == []
        assert current.unresolved_wishes == [] and not current.unresolved_wishes_acknowledged


def test_unpriced_plan_shopping_and_pdf_without_store(client: TestClient) -> None:
    from app.services.contracts import Tool
    from tests.factories import make_ingredient
    from tests.test_planner import _fixed_cost_catalog, _fixed_request

    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        catalog.add_ingredient(make_ingredient())
        for tool_id in ("stove", "pot"):
            catalog.add_tool(Tool(id=tool_id, name=tool_id, kind="utensil"))
        for recipe in _fixed_cost_catalog():
            catalog.add_recipe(recipe)
        survey = _fixed_request(budget_kopecks=None, store_id=None)
        ProfileService(session).save_profile(FamilyProfile.model_validate({
            key: value for key, value in survey.model_dump().items()
            if key in FamilyProfile.model_fields and key != "schema_version"
        }))
        ProfileService(session).save_week_request(survey)
        service = PlannerService(session)
        result = service.generate_for_week(survey.week_key)
        assert result.status == "ready", result.reasons
        preview_id = service.save_draft(result)
    # Обычный поток не требует магазина, бюджета и цен ни на одном шаге.
    setup = client.get("/setup")
    assert setup.status_code == 200
    assert 'name="store_id"' not in setup.text and 'name="budget_rub"' not in setup.text
    for step in (1, 2, 3):
        survey_step = client.get(f"/survey?week={survey.week_key}&step={step}")
        assert survey_step.status_code == 200
        assert 'name="store_id"' not in survey_step.text and 'name="budget_rub"' not in survey_step.text
    preview = client.get(f"/preview?id={preview_id}")
    assert preview.status_code == 200 and "Принять меню на 7 дней" in preview.text
    assert "Стоимость продуктов" not in preview.text
    assert "0.00 ₽" not in preview.text and "неизвестный бюджет" not in preview.text.lower()
    accepted = post(client, "/accept", {"plan_id": str(preview_id), "version": "1"})
    assert accepted.status_code == 303
    plan_path = accepted.headers["location"]
    plan_id = parse_qs(urlsplit(plan_path).query)["id"][0]
    page = client.get(plan_path)
    assert page.status_code == 200 and "Количество продуктов рассчитано по меню" in page.text
    assert 'action="/reprice"' not in page.text and "Покупка:" not in page.text
    assert "0.00 ₽" not in page.text and "₽" not in page.text
    shopping = client.get(f"/shopping?id={plan_id}")
    assert shopping.status_code == 200
    assert "Овсянка" in shopping.text and "2\u00a0625\u00a0г" in shopping.text
    assert "Итого" not in shopping.text and "Магазин:" not in shopping.text
    checked = post(client, "/shopping/check", {
        "plan_id": plan_id, "ingredient_id": "1", "previous": "0", "bought": "on",
    })
    assert checked.status_code == 303
    with session_scope(factory(client)) as session:
        assert PlannerService(session).shopping_checks(int(plan_id)) == {1: True}
    pdf = client.get(f"/pdf?id={plan_id}")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    # Основная навигация не ведёт к ценовым инструментам: они вне обычного потока.
    for path in ("/", "/plan?id=" + plan_id, "/shopping?id=" + plan_id):
        page = client.get(path)
        assert page.status_code == 200
        main_nav = page.text.split('aria-label="Основная навигация"', 1)[1].split("</nav>", 1)[0]
        assert 'href="/prices"' not in main_nav and 'href="/stores"' not in main_nav
        assert 'aria-label="Администрирование"' not in page.text
        assert "data-mode=" not in page.text
        assert "admin-only" not in page.text and "user-only" not in page.text
    # P1-08: пояснение про стоимость есть в /plan и /shopping со ссылкой «Как посчитать стоимость».
    for path in ("/plan?id=" + plan_id, "/shopping?id=" + plan_id):
        page = client.get(path)
        assert "Цены не подключены: показаны только продукты и количества." in page.text
        assert 'href="/prices' in page.text


def test_archived_quote_renders_in_plan_shopping_and_pdf_without_rewriting(
    client: TestClient,
) -> None:
    from app.services.prices.planning import CostService

    week, _ = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        profiles = ProfileService(session)
        profile = profiles.get_profile()
        assert profile is not None and profile.store_id is not None
        request, version = profiles.get_week_request(week)
        # Настоящая архивная котировка: бюджет и магазин задаются явно для ценового входа.
        priced = request.model_copy(update={
            "budget_kopecks": 700001, "store_id": profile.store_id,
        })
        profiles.save_week_request(priced, expected_version=version)
        cost = CostService(session)
        result = cost.generate_for_week(week)
        assert result.status == "ready", result.reasons
        plan_id = cost.save_plan(result)
        plan = cost.get_document(plan_id)
        assert plan.basket_quote is not None and plan.basket_quote.total_kopecks == 39996
        original_json = session.get(PlanRow, plan_id).snapshot_json

    page = client.get(f"/plan?id={plan_id}")
    assert page.status_code == 200
    assert "Покупка:" in page.text and "399.96" in page.text
    shopping = client.get(f"/shopping?id={plan_id}")
    assert shopping.status_code == 200
    assert "Итого 399.96" in shopping.text and "Магазин:" in shopping.text
    assert "Synthetic адрес" in shopping.text
    pdf = client.get(f"/pdf?id={plan_id}")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    # Просмотр/PDF читают снимок и не переписывают сохранённый JSON.
    with session_scope(factory(client)) as session:
        assert session.get(PlanRow, plan_id).snapshot_json == original_json


def test_settings_change_refreshes_existing_survey_and_preserves_accepted_snapshot(
    client: TestClient,
) -> None:
    week, ingredient_id = seed_synthetic(client)
    initial = post(client, "/generate", {"week": week, "version": "1"})
    first_preview = preview_id(initial)
    accepted = post(client, "/accept", {"plan_id": str(first_preview), "version": "1"})
    accepted_id = preview_id(accepted)
    with session_scope(factory(client)) as session:
        original_json = session.get(PlanRow, accepted_id).snapshot_json
        forbidden = CatalogService(session).add_ingredient(Ingredient(
            id=0, name="Арахис", aliases=["земляной орех"], unit="g", composition_reviewed=True,
            department="бакалея",
        ))
    settings = fields(client, "/setup", "/setup")
    settings.update(
        member_id=["anna", "child"], member_label=["Анна", "Ребёнок"], member_kcal=["2400", "1800"],
        restrictions_answer="specified", excluded_ingredient_ids=str(forbidden.id),
        address="Москва, Семейная улица, 3", latitude="", longitude="",
    )
    assert post(client, "/setup", settings).status_code == 303
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        profile = service.get_profile()
        assert profile is not None and profile.location_query is not None
        assert profile.location_query.address == "Москва, Семейная улица, 3"
        assert profile.excluded_ingredient_ids == [forbidden.id]
        assert [member.id for member in profile.members] == ["anna", "child"]
        assert service.get_week_request(week)[0].members[1].id == "boris"
        assert session.get(PlanRow, accepted_id).snapshot_json == original_json
    survey = fields(client, f"/survey?week={week}", f"/survey/{week}")
    assert not any(name.startswith("member_") for name in survey)
    # Запрос из уже открытой анкеты: её версия ещё прежняя, профиль уже новый.
    second_preview = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    with session_scope(factory(client)) as session:
        service = PlannerService(session)
        document = service.get_document(second_preview)
        request = document.request_snapshot
        assert [(member.id, member.kcal_target) for member in request.members] == [
            ("anna", Decimal(2400)), ("child", Decimal(1800)),
        ]
        assert request.excluded_ingredient_ids == [forbidden.id]
        assert request.location_query.address == "Москва, Семейная улица, 3"
        assert all({portion.member_id for portion in entry.portions} == {"anna", "child"}
                   for entry in document.entries)
        assert document.excluded_ingredients[forbidden.id].aliases == ["земляной орех"]
        assert ProfileService(session).get_week_request(week)[1] == 2
        assert session.get(PlanRow, accepted_id).snapshot_json == original_json
        assert service.get_active_plan(week).request_snapshot.members[1].id == "boris"
    assert post(client, "/accept", {"plan_id": str(second_preview), "version": "2"}).status_code == 303
    # Повторный расчёт через форму не требует ни полей семьи, ни повторного подтверждения ограничений.
    survey = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    survey["action"] = "generate"
    survey.update(member_id="intruder", member_label="Подмена", member_kcal="1",
                  restrictions_answer="none")
    assert post(client, f"/survey/{week}", survey).status_code == 303
    with session_scope(factory(client)) as session:
        assert session.get(PlanRow, accepted_id).snapshot_json == original_json
    # Новое строгое исключение из настроек немедленно блокирует весь текущий каталог.
    settings = fields(client, "/setup", "/setup")
    settings["excluded_ingredient_ids"] = str(ingredient_id)
    assert post(client, "/setup", settings).status_code == 303
    survey = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    survey["action"] = "generate"
    response = post(client, f"/survey/{week}", survey)
    assert response.status_code == 200 and "Не удалось составить меню на 7 дней" in response.text
    with session_scope(factory(client)) as session:
        active = PlannerService(session).get_active_plan(week)
        assert active.request_snapshot.excluded_ingredient_ids == [forbidden.id]
        stored = ProfileService(session).get_week_request(week)[0]
        assert stored.excluded_ingredient_ids == [ingredient_id]
        assert session.get(PlanRow, accepted_id).snapshot_json == original_json


def test_direct_generation_retry_uses_refreshed_version_when_profile_is_incomplete(
    client: TestClient,
) -> None:
    week, _ = seed_synthetic(client)
    # Настоящая неполнота профиля: нет явного ответа об ограничениях питания.
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        profile = service.get_profile()
        assert profile is not None and profile.restrictions_answered
        service.save_profile(
            profile.model_copy(update={"restrictions_answered": False}),
            expected_version=service.get_profile_version(),
        )
    response = post(client, "/generate", {"week": week, "version": "1"})
    assert response.status_code == 200
    assert "не получен явный ответ об ограничениях питания" in response.text
    reader = FormReader("/generate")
    reader.feed(response.text)
    retry = {name: values[0] for name, values in reader.fields.items()}
    assert retry["version"] == "2"
    assert post(client, "/generate", retry).status_code == 200
    with session_scope(factory(client)) as session:
        stored = ProfileService(session).get_week_request(week)
        assert stored[1] == 2 and not stored[0].restrictions_answered
        assert session.scalar(select(PlanRow)) is None


@pytest.mark.parametrize("simplified", [False, True])
def test_menu_replacement_keeps_exclusions_and_original_servings(
    client: TestClient, simplified: bool,
) -> None:
    week, _ = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        fish = catalog.add_ingredient(Ingredient(
            id=0, name="Треска", unit="g", department="рыба", composition_reviewed=True, aliases=["рыба"],
        ))
        profile_service = ProfileService(session)
        profile = profile_service.get_profile()
        profile.excluded_ingredient_ids = [fish.id]
        profile_service.save_profile(profile)
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    data.update(menu_excluded_ingredient_ids=str(fish.id), action="next")
    assert post(client, f"/survey/{week}", data).status_code == 303
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data["action"] = "generate"
    initial_draft = preview_id(post(client, f"/survey/{week}", data))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={initial_draft}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        planner = PlannerService(session)
        original = planner.get_document(accepted_id)
        original_json = session.get(PlanRow, accepted_id).snapshot_json
        breakfast = next(entry for entry in original.entries if entry.day == 0 and entry.meal == "zavtrak")
        recipe = next(
            snap.recipe for snap in original.recipe_snapshots if snap.recipe.id == breakfast.recipe_id
        )
        if simplified:
            assert recipe.nutrition.per_portion is not None
            recipe = recipe.model_copy(deep=True, update={
                "portion_weight_g": None,
                "nutrition": recipe.nutrition.model_copy(update={
                    "per_100g": None,
                    "per_portion": recipe.nutrition.per_portion.scaled(Decimal("1.01")),
                }),
            })
        catalog = CatalogService(session)
        alternative = catalog.add_recipe(recipe.model_copy(deep=True, update={
            "id": 0, "title_ru": "Новый завтрак",
            "source": SourceRef(name="manual", source_id="replacement"),
        }))
        catalog.approve_recipe(alternative.id)
    data = fields(client, f"/plan?id={accepted_id}", "/replace")
    data.update(day="0", meal="zavtrak", recipe_id=str(alternative.id))
    new_draft = preview_id(post(client, "/replace", data))
    accepted_replacement = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={new_draft}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        planner = PlannerService(session)
        replacement = planner.get_document(accepted_replacement)
        assert replacement.request_snapshot.menu_excluded_ingredient_ids == [fish.id]
        assert replacement.request_snapshot.excluded_ingredient_ids == [fish.id]
        assert replacement.excluded_ingredients[fish.id].aliases == ["рыба"]
        entry = next(entry for entry in replacement.entries if entry.day == 0 and entry.meal == "zavtrak")
        assert entry.recipe_id == alternative.id
        assert [portion.servings for portion in entry.portions] == [
            portion.servings for portion in breakfast.portions
        ]
        if simplified:
            assert all(portion.weight_g is None for portion in entry.portions)
            assert [portion.nutrients.kcal for portion in entry.portions] == [
                portion.nutrients.kcal * Decimal("1.01") for portion in breakfast.portions
            ]
        else:
            assert entry.portions == breakfast.portions
        assert replacement.price_snapshot is None and replacement.basket_quote is None
        assert session.get(PlanRow, accepted_id).snapshot_json == original_json
        assert planner.get_metadata(accepted_id)["state"] == "superseded"


@pytest.mark.parametrize("duration", [7, 31])
def test_calendar_period_web_generation_last_day_replacement_and_history(client: TestClient, duration: int):
    from datetime import date

    from tests.factories import make_recipe
    from tests.test_periods import seed_period_catalog

    with session_scope(factory(client)) as session:
        seed_period_catalog(session)
    assert post(client, "/week", {"week_key": "2026-W50"}).status_code == 303
    data = fields(client, "/survey?week=2026-W50&step=3", "/survey/2026-W50")
    data.update(start_date="2026-12-29", duration_days=str(duration), action="generate")
    draft_id = preview_id(post(client, "/survey/2026-W50", data))
    preview = client.get(f"/preview?id={draft_id}")
    assert preview.status_code == 200 and f"Принять меню на {pages.days_word(duration)}" in preview.text
    assert f'max="{duration * 3}"' in preview.text
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        original_json = session.get(PlanRow, accepted_id).snapshot_json
        replacement = CatalogService(session).add_recipe(make_recipe(
            id=100, title="Замена последнего дня", kcal_per_portion="450",
        ))
    data = fields(client, f"/plan?id={accepted_id}", "/replace")
    data.update(day=str(duration - 1), meal="zavtrak", recipe_id=str(replacement.id))
    changed_id = preview_id(post(client, "/replace", data))
    new_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={changed_id}", "/accept"),
    ))
    page = client.get(f"/plan?id={new_id}")
    assert f'data-day="{duration - 1}"' in page.text and "Замена последнего дня" in page.text
    assert f'data-day="{duration}"' not in page.text
    key = f"2026-12-29-P{duration}"
    saved = fields(client, f"/survey?week={key}&step=3", f"/survey/{key}")
    assert saved["start_date"] == "2026-12-29" and saved["duration_days"] == str(duration)
    with session_scope(factory(client)) as session:
        planner = PlannerService(session)
        plan = planner.get_document(new_id)
        assert plan.request_snapshot.start_date == date(2026, 12, 29)
        assert plan.request_snapshot.duration_days == duration and len(plan.entries) == duration * 3
        assert session.get(PlanRow, accepted_id).snapshot_json == original_json
    assert client.get(f"/plan?id={accepted_id}").status_code == 200
    shopping = client.get(f"/shopping?id={new_id}")
    assert shopping.status_code == 200 and pages.quantity(375 * duration, "g") in shopping.text
    pdf = client.get(f"/pdf?id={new_id}")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    history = client.get("/?week=2026-W48")
    assert history.text.index(plan.request_snapshot.end_date.isoformat()) < history.text.index("2026-12-13")

def test_priced_documents_cannot_be_accepted_or_replaced_through_ordinary_web(
    client: TestClient,
) -> None:
    """Обычный веб-поток не принимает и не заменяет ценовое меню.

    Ценовой черновик создаётся явно (`mp prices reprice`). Если бы /preview или
    /accept пересчитывали его через PlannerService, котировка молча исчезла бы
    и непроверенная по цене ревизия стала бы активной (шаг 6, план C.1).
    """
    from app.services.prices.planning import CostService

    week, _ = seed_synthetic(client)
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    with session_scope(factory(client)) as session:
        cost = CostService(session)
        result = cost.reprice(draft_id, PricesService(session).build_snapshot(
            1, cost.get_document(draft_id).request_snapshot.shopping_date, True,
        ))
        priced_id = cost.save_draft(result)
        priced = cost.get_document(priced_id)
        quote = priced.basket_quote if isinstance(priced, MenuPlan) else priced.quote
        assert priced.price_snapshot is not None and quote is not None
        accepted_before = session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1))
        snapshot_before = session.get(PlanRow, priced_id).snapshot_json
    preview = client.get(f"/preview?id={priced_id}")
    assert preview.status_code == 400
    # Ценовое меню через обычный веб-поток отклоняется понятным текстом (E2E-14).
    assert "меню рассчитано с ценами" in preview.text.casefold()
    assert 'action="/accept"' not in preview.text
    accept = post(client, "/accept", {"plan_id": str(priced_id), "version": "1"})
    assert accept.status_code == 400
    with session_scope(factory(client)) as session:
        active = session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1))
        assert active == accepted_before
        assert session.get(PlanRow, priced_id).snapshot_json == snapshot_before
    replacement = post(client, "/replace", {
        "plan_id": str(priced_id), "day": "0", "meal": "zavtrak", "recipe_id": "1", "version": "1",
    })
    assert replacement.status_code in {400, 409}
    with session_scope(factory(client)) as session:
        assert session.scalar(select(PlanRow.id).where(PlanRow.is_active == 1)) == accepted_before
        assert session.get(PlanRow, priced_id).snapshot_json == snapshot_before

def test_archived_quote_without_snapshot_renders_without_store_line(
    client: TestClient,
) -> None:
    """Архивная котировка без снимка цен не падает и не выдумывает магазин.

    Старый JSON мог сохранить basket_quote без price_snapshot; шаблон обязан
    отрисовать суммы и не ссылаться на отсутствующий снимок.
    """
    from app.services.prices.planning import CostService

    week, _ = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        profiles = ProfileService(session)
        profile = profiles.get_profile()
        assert profile is not None and profile.store_id is not None
        request, version = profiles.get_week_request(week)
        priced = request.model_copy(update={
            "budget_kopecks": 700001, "store_id": profile.store_id,
        })
        profiles.save_week_request(priced, expected_version=version)
        cost = CostService(session)
        result = cost.generate_for_week(week)
        assert result.status == "ready", result.reasons
        plan_id = cost.save_plan(result)
        document = cost.get_document(plan_id)
        assert isinstance(document, MenuPlan) and document.basket_quote is not None
        legacy = document.model_copy(deep=True)
        legacy.price_snapshot = None
        original_json = session.get(PlanRow, plan_id).snapshot_json
        # Имитируем именно архивный документ: котировка есть, снимка цен нет.
        legacy_json = legacy.model_dump_json()
        session.get(PlanRow, plan_id).snapshot_json = legacy_json
        session.flush()
    page = client.get(f"/plan?id={plan_id}")
    assert page.status_code == 200
    assert "399.96" in page.text
    assert "Магазин:" not in page.text
    shopping = client.get(f"/shopping?id={plan_id}")
    assert shopping.status_code == 200
    assert "399.96" in shopping.text
    assert "Магазин:" not in shopping.text
    pdf = client.get(f"/pdf?id={plan_id}")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    with session_scope(factory(client)) as session:
        assert session.get(PlanRow, plan_id).snapshot_json == legacy_json
        assert session.get(PlanRow, plan_id).snapshot_json != original_json


@pytest.mark.parametrize("bad_week", ["2026-W99", "2026-49", "abc", "2026-01-05-P8"])
def test_bad_week_on_home_shows_current_period_with_notice(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, bad_week: str,
) -> None:
    """E2E-05: кривой `?week=` не даёт 400 — подставляем текущий период и плашку."""
    seed_synthetic(client)
    current = "2026-W50"
    monkeypatch.setattr(pages, "_week", lambda: current)
    response = client.get(f"/?week={bad_week}")
    assert response.status_code == 200
    assert "Такого периода нет, показан текущий период" in response.text
    assert 'name="week_key" value="2026-W50"' in response.text
    # Валидный ключ плашку не показывает.
    ok = client.get("/?week=2026-W49")
    assert ok.status_code == 200
    assert "Такого периода нет, показан текущий период" not in ok.text


@pytest.mark.parametrize("bad_week", ["2026-W99", "2026-49", "abc", "2026-01-05-P8"])
def test_bad_week_navigation_redirects_home_instead_of_error_page(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, bad_week: str,
) -> None:
    """E2E-05: `/plan?week=<плохой>` и соседние страницы уводят на главную."""
    seed_synthetic(client)
    monkeypatch.setattr(pages, "_week", lambda: "2026-W50")
    for page in ("survey", "candidates", "plan", "shopping"):
        response = client.get(f"/{page}?week={bad_week}", follow_redirects=False)
        assert response.status_code == 303, page
        location = response.headers["location"]
        assert location.startswith("/?week=") and "period_unknown=1" in location, (page, location)
        followed = client.get(location)
        assert followed.status_code == 200
        assert "Такого периода нет, показан текущий период" in followed.text


def test_survey_marks_current_step_with_accent_marker(client: TestClient) -> None:
    """E2E-21: активный шаг анкеты помечен aria-current и получает акцентный стиль."""
    week, _ = seed_synthetic(client)
    for step in (1, 2, 3):
        response = client.get(f"/survey?week={week}&step={step}")
        assert response.status_code == 200
        body = response.text
        assert f'<li aria-current="step">{step}.' in body
        assert body.count('aria-current="step"') == 1
    css = client.get(pages.templates.env.globals["asset_url"]("styles.css")).text
    # Правило для активного шага реально доставляется браузеру вместе со стилями.
    assert '.step-list li[aria-current="step"]' in css
    assert "font-weight: 700" in css.split('.step-list li[aria-current="step"]')[1].split('}')[0]
    assert "var(--accent)" in css.split('.step-list li[aria-current="step"]')[1].split('}')[0]


def test_main_navigation_has_no_saved_weeks_duplicate(client: TestClient) -> None:
    """E2E-22: верхнее меню без дубля «Покупок» и без админ-пунктов; анкета — в истории."""
    week, _ = seed_synthetic(client)
    home = client.get("/?week=" + week)
    assert home.status_code == 200
    nav = home.text.split('aria-label="Основная навигация"', 1)[1].split("</nav>", 1)[0]
    # «Меню» и «Покупки» больше не делят якорь /#saved-weeks, покупки — только из меню.
    assert nav.count('href="/#saved-weeks"') == 0
    assert 'href="/shopping' not in nav and "Покупки" not in nav
    # «Анкета периода» остаётся доступной из истории на главной, но её нет в шапке.
    assert 'href="/survey' not in nav
    assert f'href="/survey?week={week}"' in home.text
    # Есть анкета периода — «Меню» ведёт на план этого периода.
    assert f'href="/plan?week={week}"' in nav
    # P1-11: у страницы ошибки «К новому расчёту» ведёт на /start, якоря /#new-calculation нет.
    error = client.get("/unknown-route", follow_redirects=False)
    assert error.status_code == 404
    assert 'href="/start">К новому расчёту</a>' in error.text
    assert "/#new-calculation" not in error.text


def test_main_navigation_without_week_falls_back_to_home(client: TestClient) -> None:
    """E2E-22: простой поток — «Новое меню» и «Рецепты» в основной навигации.

    Верхнее меню не содержит админ-разделов; настройки семьи открываются из
    содержимого главной, а не из шапки.
    """
    week, _ = seed_synthetic(client)
    response = client.get("/setup")
    assert response.status_code == 200
    nav = response.text.split('aria-label="Основная навигация"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/start">🍽️ Новое меню' in nav
    assert 'href="/recipes">📖 Рецепты' in nav
    assert 'href="/#saved-weeks"' not in nav
    for href in (
        "/catalog", "/stores", "/prices", "/recipes/import", "/my-recipes", "/survey", "/candidates",
    ):
        assert f'href="{href}' not in nav
    assert 'aria-label="Администрирование"' not in response.text
    home = client.get(f"/?week={week}")
    assert home.status_code == 200
    assert 'href="/setup"' in home.text
    assert f'href="/survey?week={week}"' in home.text

def test_no_admin_nav_or_mode_switch_and_price_pages_available_directly(
    client: TestClient,
) -> None:
    """Страницы цен и магазинов доступны как обычные; админ-навигации и режима нет."""
    week, _ = seed_synthetic(client)
    paths = ("/", "/start", "/setup", f"/?week={week}")
    for path in paths:
        page = client.get(path)
        assert page.status_code == 200
        assert 'href="/stores"' not in page.text and 'href="/prices"' not in page.text
        assert 'aria-label="Администрирование"' not in page.text
        assert "data-mode=" not in page.text
        assert 'class="mode-switch"' not in page.text
        assert "data-mode-choice" not in page.text
        assert "admin-only" not in page.text and "user-only" not in page.text
    # Без админ-режима главная ведёт к настройкам семьи и анкете периода.
    home = client.get(f"/?week={week}").text
    assert 'href="/setup"' in home
    assert f'href="/survey?week={week}"' in home
    # Легаси-cookie не включает админ-интерфейс.
    client.cookies.set("mp_mode", "admin")
    try:
        legacy = client.get(f"/?week={week}")
    finally:
        client.cookies.delete("mp_mode")
    assert legacy.status_code == 200
    assert 'aria-label="Администрирование"' not in legacy.text
    assert "data-mode=" not in legacy.text
    assert 'class="mode-switch"' not in legacy.text
    # Инструменты цен открываются по прямому URL без предупреждений о режиме.
    stores = client.get("/stores")
    assert stores.status_code == 200
    assert "Торговая точка" in stores.text
    assert "раздел администратора" not in stores.text
    assert "режиме «Админ»" not in stores.text
    prices = client.get("/prices")
    assert prices.status_code == 200
    assert "Цены и подтверждённые товары" in prices.text
    assert "режиме «Админ»" not in prices.text

def test_candidates_failure_screen_offers_survey_and_setup_instead_of_retry(
    client: TestClient,
) -> None:
    """E2E-16: экран «Кандидаты» после неудачи не зацикливает повторную генерацию."""
    week, _ = seed_synthetic(client)
    # Убираем технику: ни один рецепт не подойдёт, причина — tool_missing.
    with session_scope(factory(client)) as session:
        service = ProfileService(session)
        profile = service.get_profile()
        assert profile is not None
        service.save_profile(profile.model_copy(update={"available_tool_ids": []}))
    response = client.get(f"/candidates?week={week}")
    assert response.status_code == 200
    body = response.text
    # Заголовок отражает причину, а не «Анкета сохранена».
    assert "Почему не удалось собрать меню" in body
    assert "Анкета сохранена" not in body
    # Повторная генерация не предлагается — вместо неё шаги исправления.
    assert 'action="/generate"' not in body
    assert 'href="/survey?week=' + week + '&amp;step=1"' in body
    assert 'href="/setup#kitchen-tools"' in body
    # Коды причин заменены русскими подписями.
    assert "Нет нужной техники или посуды" in body
    for code in ("not_approved", "meal_mismatch", "composition_unknown", "tool_missing"):
        assert f">{code}<" not in body
    assert "Нет нужной техники или посуды" in body or "Рецепт не одобрен для меню" in body


# ---------------------------------------- E2E-07/19/20/26/27: тексты и разметка


def test_catalog_example_documents_are_non_empty_and_copyable(client: TestClient) -> None:
    """E2E-07: примеры JSON не содержат пустых имён и копируются как осмысленные.

    P1-03: тяжёлые формы примеров открываются по одной — по ссылке «Добавить»
    (`?kind=…&edit=…:new`), без админ-режима.
    """
    recipe_body = client.get("/catalog?kind=recipe&edit=recipe:new").text
    ingredient_body = client.get("/catalog?kind=ingredient&edit=ingredient:new").text
    tool_body = client.get("/catalog?kind=tool&edit=tool:new").text
    assert "Морковь" in recipe_body and "Морковь с чесноком" in recipe_body
    assert "Морковь" in ingredient_body and "Сковорода-гриль" in tool_body
    for body in (recipe_body, ingredient_body, tool_body):
        assert '"name": ""' not in body and '"title_ru": ""' not in body


def test_empty_ingredient_through_web_form_returns_400_not_409(client: TestClient) -> None:
    """E2E-07: пустое имя — понятная ошибка валидации, а не конфликт UNIQUE."""
    document = Ingredient(id=0, name="   ", unit="g", department="прочее").model_dump_json()
    response = post(client, "/catalog/ingredient", {"document": document})
    assert response.status_code == 400
    assert "Укажите название продукта" in response.text


def test_page_titles_are_human_readable(client: TestClient) -> None:
    """E2E-26: у каждой страницы свой заголовок без «mp»."""
    week, _ = seed_synthetic(client)
    for path, title in [
        ("/start", "Составить меню"),
        ("/setup", "Настройки семьи"),
        ("/catalog", "Каталог рецептов и продуктов"),
        (f"/survey?week={week}", "Анкета, шаг 1"),
    ]:
        page = client.get(path)
        assert page.status_code == 200
        assert f"<title>{title} —" in page.text, path
        assert "<title>mp" not in page.text
    # Периодная история главной по-прежнему называется «Главная».
    home = client.get(f"/?week={week}")
    assert home.status_code == 200
    assert "<title>Главная —" in home.text


def test_month_menu_uses_singular_day_word_in_titles(client: TestClient) -> None:
    """E2E-19: «31 день», а не «31 дней» — в тексте и в заголовке вкладки."""
    week, _ = seed_synthetic(client)
    data = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    data.update(start_date="2026-12-01", duration_days="31", action="generate")
    preview = post(client, f"/survey/{week}", data)
    draft_id = preview_id(preview)
    page = client.get(f"/preview?id={draft_id}")
    assert page.status_code == 200
    assert "31 день" in page.text
    assert "31 дней" not in page.text
    assert "Принять меню на 31 день" in page.text


# ------------------------------------------------ R1: заголовок страницы ошибки


def test_bad_input_error_page_title_is_not_none(client: TestClient) -> None:
    """R1: 400 BadInputError не печатает литерал «None» в <h1>/<title>."""
    document = Ingredient(id=0, name="   ", unit="g", department="прочее").model_dump_json()
    response = post(client, "/catalog/ingredient", {"document": document})
    assert response.status_code == 400
    assert "Укажите название продукта" in response.text
    assert "None" not in response.text
    assert "<h1>Не удалось выполнить действие</h1>" in response.text
    assert "<title>Не удалось выполнить действие" in response.text


def test_conflict_error_page_title_is_conflict(client: TestClient) -> None:
    """R1: 409 показывает заголовок «Данные изменились», а не «None»."""
    week, ingredient_id = seed_synthetic(client)
    data = fields(client, f"/survey?week={week}", f"/survey/{week}")
    data["menu_excluded_ingredient_ids"] = str(ingredient_id)
    assert post(client, f"/survey/{week}", data).status_code == 303
    response = post(client, f"/survey/{week}", {**data, "menu_excluded_ingredient_ids": []})
    assert response.status_code == 409
    assert "None" not in response.text
    assert "<h1>Данные изменились</h1>" in response.text
    assert "<title>Данные изменились" in response.text


# ------------------------------------------------- P0-02: замена и ограничения


def _add_nut_recipe(client: TestClient, ingredient_id: int, title: str) -> int:
    """Утверждённый рецепт с ореховым ингредиентом (P0-02)."""
    with session_scope(factory(client)) as session:
        per_portion = Nutrients(kcal=Decimal("450"), protein_g=Decimal(15), fat_g=Decimal(15),
                                carbs_g=Decimal(60))
        recipe = Recipe(
            id=0, revision=1, status="needs_review", title_ru=title,
            source=SourceRef(name="test", source_id=f"nut-{title}"),
            ingredients=[RecipeIngredient(ingredient_id=ingredient_id, quantity=Decimal(50), unit="g")],
            tool_ids=["stove", "pot"],
            steps=["Смешайте и подайте к столу."],
            base_servings=Decimal(4), portion_weight_g=Decimal(300),
            nutrition=RecipeNutrition(
                per_portion=per_portion, per_100g=per_portion.scaled(Decimal(1) / 3), precision="manual",
            ),
            metadata=RecipeMetadata(
                primary_meal="zavtrak", meal_types=["zavtrak"],
                total_min=10, active_min=5, allergens=["tree_nuts"],
            ),
            portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal(2), step=Decimal("0.25")),
            scale_rules=ScaleRules(scalable=True, min=Decimal("0.5"), max=Decimal(3)),
        )
        catalog = CatalogService(session)
        saved = catalog.add_recipe(recipe)
        return catalog.approve_recipe(saved.id).id


def test_replace_form_hides_forbidden_recipes_and_post_rejects_them(client: TestClient) -> None:
    """P0-02: форма замены не показывает рецепт с аллергеном, POST с ним — 400 без ревизии."""
    week, _ = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        catalog = CatalogService(session)
        nut = catalog.add_ingredient(Ingredient(
            id=0, name="Орех", unit="g", department="бакалея",
            allergens=["tree_nuts"], composition_reviewed=True,
        ))
        nut_id = nut.id
        profiles = ProfileService(session)
        profile = profiles.get_profile()
        assert profile is not None
        profile.allergen_exclusions = ["tree_nuts"]
        profiles.save_profile(profile)
        request, version = profiles.get_week_request(week)
        profiles.save_week_request(
            request.model_copy(update={"allergen_exclusions": ["tree_nuts"]}),
            expected_version=version,
        )
    forbidden_id = _add_nut_recipe(client, nut_id, "Ореховый завтрак")
    draft_id = preview_id(post(client, "/draft/new", {"week": week, "version": "2"}))
    preview = client.get(f"/preview?id={draft_id}")
    assert preview.status_code == 200
    assert "Ореховый завтрак" not in preview.text
    assert "аллергены" in preview.text
    assert "Synthetic zavtrak 0" in preview.text
    with session_scope(factory(client)) as session:
        before = len(session.scalars(select(PlanRow)).all())
    data = fields(client, f"/preview?id={draft_id}", "/replace")
    data.update({
        "plan_id": str(draft_id), "version": "2", "day": "0", "meal": "zavtrak",
        "recipe_id": str(forbidden_id), "servings_anna": "1.5", "servings_boris": "1.5",
    })
    response = post(client, "/replace", data)
    assert response.status_code == 400, response.text
    assert "аллерген" in response.text and "орехи" in response.text
    with session_scope(factory(client)) as session:
        assert len(session.scalars(select(PlanRow)).all()) == before


def test_replace_wrong_portions_explains_allowed_range(client: TestClient) -> None:
    """P0-02: ручная порция вне правил рецепта — 400 с допустимым диапазоном и шагом."""
    week, _ = seed_synthetic(client)
    with session_scope(factory(client)) as session:
        profiles = ProfileService(session)
        request, version = profiles.get_week_request(week)
        profiles.save_week_request(request, expected_version=version)
    draft_id = preview_id(post(client, "/draft/new", {"week": week, "version": "2"}))
    data = fields(client, f"/preview?id={draft_id}", "/replace")
    data.update({
        "plan_id": str(draft_id), "version": "2", "day": "0", "meal": "zavtrak",
        "recipe_id": "1", "servings_anna": "1000", "servings_boris": "1000",
    })
    response = post(client, "/replace", data)
    assert response.status_code == 400, response.text
    assert "порция" in response.text.casefold()
    assert "шагом 0,25" in response.text
    assert "portion_rules" not in response.text


# ------------------------------------------- P0-03: принятие замены и kcal-допуск


def _add_over_kcal_recipe(client: TestClient, ingredient_id: int) -> int:
    """Утверждённый завтрак 900 ккал/порция: замена выводит день за ±5% (P0-03)."""
    with session_scope(factory(client)) as session:
        per_portion = Nutrients(kcal=Decimal("900"), protein_g=Decimal("20"), fat_g=Decimal("20"),
                                carbs_g=Decimal("60"))
        recipe = Recipe(
            id=0, revision=1, status="needs_review", title_ru="Калорийный завтрак",
            source=SourceRef(name="test", source_id="over-kcal"),
            ingredients=[RecipeIngredient(ingredient_id=ingredient_id, quantity=Decimal(200), unit="g")],
            tool_ids=["stove", "pot"],
            steps=["Смешайте и подайте к столу."],
            base_servings=Decimal(4), portion_weight_g=Decimal(300),
            nutrition=RecipeNutrition(
                per_portion=per_portion, per_100g=per_portion.scaled(Decimal(1) / 3), precision="manual",
            ),
            metadata=RecipeMetadata(
                primary_meal="zavtrak", meal_types=["zavtrak"], total_min=10, active_min=5,
            ),
            portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("2"), step=Decimal("0.25")),
            scale_rules=ScaleRules(scalable=True, min=Decimal("0.5"), max=Decimal("3")),
        )
        catalog = CatalogService(session)
        saved = catalog.add_recipe(recipe)
        return catalog.approve_recipe(saved.id).id


def test_replacement_over_kcal_shows_changes_and_accepts_only_confirmed(
    client: TestClient,
) -> None:
    """P0-03: замена вне ±5% ккал — блок «Что изменилось», подтверждение и принятие."""
    week, ingredient_id = seed_synthetic(client)
    first = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={first}", "/accept"),
    ))
    hot_id = _add_over_kcal_recipe(client, ingredient_id)
    data = fields(client, f"/plan?id={accepted_id}", "/replace")
    data.update({
        "day": "0", "meal": "zavtrak", "recipe_id": str(hot_id),
        "servings_anna": "1.5", "servings_boris": "1.5",
    })
    changed_id = preview_id(post(client, "/replace", data))
    page = client.get(f"/preview?id={changed_id}")
    assert page.status_code == 200
    for needle in ("Что изменилось", "было «", "Вернуть как было", "Оставить как есть",
                   "Выбрать другое блюдо", "Понимаю, что день выходит за ±5% ккал",
                   "confirm_kcal", "вне допуска ±5%"):
        assert needle in page.text, needle
    assert 'action="/accept"' in page.text
    # Без подтверждения /accept отклоняется, активное меню не меняется.
    accept_fields = fields(client, f"/preview?id={changed_id}", "/accept")
    refused = post(client, "/accept", accept_fields)
    assert refused.status_code == 409, refused.text
    with session_scope(factory(client)) as session:
        planner = PlannerService(session)
        active = session.scalar(select(PlanRow).where(PlanRow.is_active == 1))
        assert active is not None and active.id == accepted_id
        assert planner.get_metadata(accepted_id)["state"] == "accepted"
    # Активное меню показывает плашку «меню не изменилось» и ссылку продолжить замену.
    plan_page = client.get(f"/plan?id={accepted_id}")
    assert "Ваше меню не изменилось: замена не принята" in plan_page.text
    assert f'href="/preview?id={changed_id}"' in plan_page.text
    assert "Продолжить замену" in plan_page.text
    # С подтверждением замена принимается; прежняя ревизия — superseded.
    confirmed = post(client, "/accept", {**accept_fields, "confirm_kcal": "on"})
    assert confirmed.status_code == 303, confirmed.text
    new_id = preview_id(confirmed)
    with session_scope(factory(client)) as session:
        planner = PlannerService(session)
        assert planner.get_metadata(accepted_id)["state"] == "superseded"
        assert planner.get_metadata(new_id)["state"] == "accepted"
        plan = planner.get_document(new_id)
        assert plan.provenance.mode == "replacement"
        assert plan.validation is not None and not plan.validation.ok
    accepted_page = client.get(f"/plan?id={new_id}")
    assert "Ваше меню не изменилось" not in accepted_page.text


def test_successful_replacement_offers_accept_and_stale_draft_plaque(client: TestClient) -> None:
    """P0-03: замена в пределах допуска принимается, а устаревший черновик даёт плашку."""
    week, _ = seed_synthetic(client)
    first = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={first}", "/accept"),
    ))
    survey = fields(client, f"/survey?week={week}&step=3", f"/survey/{week}")
    survey["action"] = "generate"
    older_draft = preview_id(post(client, f"/survey/{week}", survey))
    with session_scope(factory(client)) as session:
        current_version = ProfileService(session).get_week_request(week)[1]
    # Замена в пределах допуска: копия блюда дня 0 с той же калорийностью и порциями.
    with session_scope(factory(client)) as session:
        planner = PlannerService(session)
        original = planner.get_document(accepted_id)
        slot = next(e for e in original.entries if e.day == 0 and e.meal == "zavtrak")
        sample = next(s.recipe for s in original.recipe_snapshots if s.recipe.id == slot.recipe_id)
        catalog = CatalogService(session)
        fresh_recipe = catalog.add_recipe(sample.model_copy(deep=True, update={
            "id": 0, "title_ru": "Замена в допуске",
            "source": SourceRef(name="manual", source_id="replacement-in-tolerance"),
        }))
        fresh_id = catalog.approve_recipe(fresh_recipe.id).id
        portions = {portion.member_id: portion.servings for portion in slot.portions or []}
    data = fields(client, f"/preview?id={older_draft}", "/replace")
    data.update({
        "day": "0", "meal": "zavtrak", "recipe_id": str(fresh_id),
        **{f"servings_{member_id}": str(servings) for member_id, servings in portions.items()},
    })
    response = post(client, "/replace", data)
    assert response.status_code == 303, response.text
    replacement_id = preview_id(response)
    page = client.get(f"/preview?id={replacement_id}")
    assert page.status_code == 200
    assert "Что изменилось" in page.text and "Это изменённое меню" in page.text
    accept_form = fields(client, f"/preview?id={replacement_id}", "/accept")
    assert accept_form["plan_id"] == str(replacement_id)
    # У готовой замены нет кнопки «Повторить расчёт»: она не должна молча
    # создавать ревизию поверх черновика замены.
    assert 'action="/generate"' not in page.text
    # Прямой POST /generate без подтверждения тоже отклоняется, а с подтверждением
    # создаёт новый черновик (замена становится устаревшей).
    retry = post(client, "/generate", {"week": week, "version": str(current_version)})
    assert retry.status_code == 409, retry.text
    assert "черновик замены" in retry.text
    # Устаревший черновик-замена показывает плашку «меню не изменилось».
    newer = preview_id(post(client, "/generate", {
        "week": week, "version": str(current_version), "confirm_retry": "on",
    }))
    stale_page = client.get(f"/preview?id={replacement_id}")
    assert stale_page.status_code == 200
    assert "только для чтения" in stale_page.text
    assert "Ваше меню не изменилось: замена не принята" in stale_page.text
    assert f'href="/plan?id={accepted_id}"' in stale_page.text
    assert "Открыть активное меню" in stale_page.text
    # Свежий черновик (не замена) — ссылка «Открыть свежий черновик», без «Продолжить замену».
    assert f'href="/preview?id={newer}"' in stale_page.text
    assert "Продолжить замену" not in stale_page.text
    with session_scope(factory(client)) as session:
        active = session.scalar(select(PlanRow).where(PlanRow.is_active == 1))
        assert active is not None and active.id == accepted_id
        assert PlannerService(session).get_metadata(newer)["state"] == "draft"


def test_replace_active_plan_after_week_request_version_advanced(client: TestClient) -> None:
    """Замена в принятом меню работает, даже если анкету периода меняли после принятия."""
    week, _ = seed_synthetic(client)
    draft_id = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={draft_id}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        profiles = ProfileService(session)
        request, version = profiles.get_week_request(week)
        original_window = request.no_repeat_days
        changed_window = 2 if original_window != 2 else 3
        profiles.save_week_request(
            request.model_copy(update={"no_repeat_days": changed_window}), expected_version=version,
        )
        planner = PlannerService(session)
        original = planner.get_document(accepted_id)
        slot = next(e for e in original.entries if e.day == 0 and e.meal == "zavtrak")
        sample = next(s.recipe for s in original.recipe_snapshots if s.recipe.id == slot.recipe_id)
        catalog = CatalogService(session)
        replacement = catalog.add_recipe(sample.model_copy(deep=True, update={
            "id": 0, "title_ru": "Замена после смены анкеты",
            "source": SourceRef(name="manual", source_id="replacement-after-version"),
        }))
        replacement_id = catalog.approve_recipe(replacement.id).id
        portions = {portion.member_id: portion.servings for portion in slot.portions or []}
    data = fields(client, f"/plan?id={accepted_id}", "/replace")
    data.update({
        "day": "0", "meal": "zavtrak", "recipe_id": str(replacement_id),
        **{f"servings_{member_id}": str(servings) for member_id, servings in portions.items()},
    })
    response = post(client, "/replace", data)
    assert response.status_code == 303, response.text
    preview = client.get(f"/preview?id={preview_id(response)}")
    assert preview.status_code == 200
    assert "Замена после смены анкеты" in preview.text
    with session_scope(factory(client)) as session:
        restored, restored_version = ProfileService(session).get_week_request(week)
        assert restored.no_repeat_days == original_window and restored_version > 2


def test_second_replacement_compares_with_active_menu_not_rejected_draft(
    client: TestClient,
) -> None:
    """«Что изменилось» сравнивает замену с активным меню, а не с непринятым черновиком."""
    week, _ = seed_synthetic(client)
    first = preview_id(post(client, "/generate", {"week": week, "version": "1"}))
    accepted_id = preview_id(post(
        client, "/accept", fields(client, f"/preview?id={first}", "/accept"),
    ))
    with session_scope(factory(client)) as session:
        planner = PlannerService(session)
        original = planner.get_document(accepted_id)
        slot = next(e for e in original.entries if e.day == 0 and e.meal == "zavtrak")
        sample = next(s.recipe for s in original.recipe_snapshots if s.recipe.id == slot.recipe_id)
        original_title = sample.title_ru
        catalog = CatalogService(session)
        first_recipe = catalog.add_recipe(sample.model_copy(deep=True, update={
            "id": 0, "title_ru": "Первая замена",
            "source": SourceRef(name="manual", source_id="first-replacement"),
        }))
        first_recipe_id = catalog.approve_recipe(first_recipe.id).id
        second_recipe = catalog.add_recipe(sample.model_copy(deep=True, update={
            "id": 0, "title_ru": "Вторая замена",
            "source": SourceRef(name="manual", source_id="second-replacement"),
        }))
        second_recipe_id = catalog.approve_recipe(second_recipe.id).id
        portions = {portion.member_id: portion.servings for portion in slot.portions or []}
    base = fields(client, f"/plan?id={accepted_id}", "/replace")

    def replace(recipe_id: int) -> int:
        data = dict(base)
        data.update({
            "day": "0", "meal": "zavtrak", "recipe_id": str(recipe_id),
            **{f"servings_{member_id}": str(servings) for member_id, servings in portions.items()},
        })
        return preview_id(post(client, "/replace", data))

    first_draft = replace(first_recipe_id)
    first_page = client.get(f"/preview?id={first_draft}")
    assert first_page.status_code == 200
    assert f"было «{original_title}»" in first_page.text
    assert "стало «Первая замена»" in first_page.text
    second_draft = replace(second_recipe_id)
    second_page = client.get(f"/preview?id={second_draft}")
    assert second_page.status_code == 200
    assert f"было «{original_title}»" in second_page.text
    assert "стало «Вторая замена»" in second_page.text
    assert "было «Первая замена»" not in second_page.text
