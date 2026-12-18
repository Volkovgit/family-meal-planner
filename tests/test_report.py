"""Отчёт: PDF из снимка MenuPlan/MenuDraft, без обращения к живым данным."""
from __future__ import annotations

import re
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pymupdf
import pytest

from app.services.contracts import (
    MEALS,
    BasketQuote,
    HomeItem,
    MenuDraft,
    MenuEntry,
    MenuEntryIngredient,
    MenuPlan,
    NotPurchasedItem,
    Portion,
    Provenance,
    PurchasePolicy,
    QuoteItem,
    RecipeIngredient,
    RecipeNutrition,
    RecipeSnapshot,
    ValidationIssue,
    ValidationResult,
)
from app.services.report import render_html, render_pdf, render_text
from tests.factories import (
    NOW,
    make_ingredient,
    make_observation,
    make_product,
    make_recipe,
    make_request,
    make_snapshot,
    nutrients,
)


def _make_plan(*, long_steps: bool = False) -> MenuPlan:
    """Локальный согласованный снимок, не зависящий от упрощённого make_plan."""
    request = make_request(budget_kopecks=50000)
    per100 = nutrients("100", "5", "3", "13")
    per_portion = per100.scaled(Decimal(4))
    recipe = make_recipe(
        portion_weight_g=Decimal("400"),
        nutrition=RecipeNutrition(
            per_100g=per100, per_portion=per_portion,
            precision="manual", source_notes="Расчёт готового блюда, проверен вручную",
        ),
        ingredients=[
            RecipeIngredient(ingredient_id=1, quantity=Decimal(200), unit="g"),
            RecipeIngredient(ingredient_id=2, quantity=Decimal(2), unit="g"),
            RecipeIngredient(ingredient_id=3, quantity=Decimal(400), unit="ml"),
        ],
    )
    if long_steps:
        recipe.steps = [
            f"Этап {index}: перемешайте ингредиенты из таблицы до однородности. "
            "Прогрейте на слабом огне 15 минут, затем проверьте готовность. "
            "Температуру и продолжительность не умножайте на масштаб рецепта."
            for index in range(1, 25)
        ]
    entries = []
    for day in range(7):
        for meal in MEALS:
            servings = [Decimal(2), Decimal(3)] if day == 0 and meal == "zavtrak" else [
                Decimal("1.5"), Decimal(2),
            ]
            scale = sum(servings) / Decimal(4)
            entries.append(MenuEntry(
                day=day, meal=meal, recipe_id=1, recipe_revision=1,
                recipe_scale=scale, cooked_servings=sum(servings), unused_servings=Decimal(0),
                portions=[
                    Portion(
                        member_id=member.id, servings=amount, weight_g=amount * 400,
                        nutrients=per_portion.scaled(amount),
                    )
                    for member, amount in zip(request.members, servings, strict=True)
                ],
                ingredients=[
                    MenuEntryIngredient(
                        ingredient_id=item.ingredient_id, quantity=item.quantity * scale, unit=item.unit,
                    ) for item in recipe.ingredients
                ],
                total_min=30, active_min=15,
            ))
    product = make_product()
    observation = make_observation(
        price_kind="loyalty", loyalty_applicable=True,
        conditions="При предъявлении карты, без минимальной суммы", product_snapshot=product,
    )
    quote = BasketQuote(
        items=[QuoteItem(
            ingredient_id=1, sku="100", name="Овсянка 900г", department="бакалея", unit="g",
            needed_qty=Decimal(3750), purchase_qty=Decimal(4500), package_count=5,
            sale_kind="pack", leftover_qty=Decimal(750), cost_kopecks=49995,
            observation_id=observation.idempotency_key, price_kind="loyalty", product_snapshot=product,
        )],
        home_items=[HomeItem(
            ingredient_id=2, needed_qty=Decimal("37.5"), unit="g",
            confirmed_for_qty=Decimal("37.5"), confirmation_status="confirmed",
        )],
        not_purchased=[NotPurchasedItem(
            ingredient_id=3, needed_qty=Decimal(7500), unit="ml", reason="Водопроводная вода",
        )],
        known_total_kopecks=49995, total_kopecks=49995,
        budget_kopecks=50000, limit_kopecks=57500,
        budget_status="within_budget", price_snapshot_id="snap1",
    )
    return MenuPlan(
        week_key=request.week_key, revision=3, request_snapshot=request,
        recipe_snapshots=[RecipeSnapshot(
            recipe=recipe, ingredients={
                1: make_ingredient(),
                2: make_ingredient(id=2, name="Соль"),
                3: make_ingredient(
                    id=3, name="Вода", unit="ml",
                    purchase_policy=PurchasePolicy(kind="not_purchased", reason="Водопроводная вода"),
                ),
                4: make_ingredient(id=4, name="Яблоки"),
            },
            tools={
                "stove": {"id": "stove", "name": "Плита", "kind": "appliance"},
                "pot": {"id": "pot", "name": "Кастрюля", "kind": "utensil"},
            },
        )],
        price_snapshot=make_snapshot(observations=[observation]), entries=entries, basket_quote=quote,
        validation=ValidationResult(ok=True),
        provenance=Provenance(algorithm_version="report-proof", seed=42, input_hash="synthetic"),
        created_at=NOW,
    )


def _pdf_text(path: Path) -> str:
    with pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
        return re.sub(r"\s+", " ", " ".join(page.get_text() for page in document)).strip()


def test_render_plan_pdf(tmp_path: Path) -> None:
    plan = _make_plan()
    text = _pdf_text(render_pdf(plan, tmp_path / "week-2026-W50-r3.pdf"))
    assert "Меню на 7 дней: 2026-12-07 — 2026-12-13" in text
    assert "Версия меню 3" in text
    assert "Покупки к меню с 07.12.2026" in text
    assert "Дата покупки" not in text and "06.12.2026" not in text
    assert "Сумма покупки 499.95 ₽" in text
    assert "3750 г" in text and "4500 г; 5 упак. по 900 г" in text
    assert "750 г" in text
    assert "Пн 07.12.2026 2000 ккал (+11,1%) 2800 ккал (+16,7%)" in text
    assert "Вт 08.12.2026 1800 ккал (+0%) 2400 ккал (+0%)" in text
    assert "Соль 37,5 г подтверждено; подтверждённый объём: 37,5 г" in text
    assert "Вода 7500 мл Водопроводная вода" in text
    assert "Аня: 2 порции, 800 г, 800 ккал" in text
    assert "Борис: 3 порции, 1200 г, 1200 ккал" in text
    assert "КБЖУ на 100 г готового блюда: 100 ккал; Б 5 / Ж 3 / У 13 г" in text
    assert "КБЖУ на стандартную порцию: 400 ккал; Б 20 / Ж 12 / У 52 г" in text
    assert "источник КБЖУ: Расчёт готового блюда" in text
    assert "Точность КБЖУ: ручная" in text
    assert "Инструменты: Плита, Кастрюля" in text
    assert "Источник: mcp; дата: 02.12.2026 12:00" in text
    assert "карта: применима" in text
    assert "условия: При предъявлении карты, без минимальной суммы" in text
    assert "Проверка ограничений выполнены" in text


def test_repeating_nutrients_fit_printable_page_and_daily_table(tmp_path: Path) -> None:
    plan = _make_plan()
    recipe = plan.recipe_snapshots[0].recipe
    assert recipe.nutrition.per_portion is not None
    recipe.portion_weight_g = Decimal(300)
    recipe.nutrition.per_100g = recipe.nutrition.per_portion.scaled(Decimal(1) / 3)
    target = render_pdf(plan, tmp_path / "repeating-nutrients.pdf")
    text = _pdf_text(target)
    assert "Б 6,7 / Ж 4 / У 17,3 г" in text
    with pymupdf.open(target) as document:
        daily_pages = [
            page.get_text() for page in document if "Калории участников по дням" in page.get_text()
        ]
        assert len(daily_pages) == 1
        assert "Пн" in daily_pages[0] and "Вс" in daily_pages[0]
        for page in document:
            for x0, _, x1, _, word, *_ in page.get_text("words"):
                assert 32 <= x0 < x1 <= page.rect.width - 32, word


def test_repeated_recipe_uses_each_entry_quantities(tmp_path: Path) -> None:
    plan = _make_plan()
    text = _pdf_text(render_pdf(plan, tmp_path / "scales.pdf"))
    large = text.split("Пн 07.12.2026, Завтрак; масштаб 1,25", 1)[1].split("Пн 07.12.2026, Обед;", 1)[0]
    small = text.split("Пн 07.12.2026, Обед; масштаб 0,88", 1)[1].split("Пн 07.12.2026, Ужин;", 1)[0]
    assert "Овсянка — 250 г" in large
    assert "Соль — 2,5 г" in large and "Вода — 500 мл" in large
    assert "Овсянка — 175 г" in small
    assert "Соль — 1,75 г" in small and "Вода — 350 мл" in small
    assert "Овсянка — 250 г" not in small


def test_render_draft_pdf_marks_unknown(tmp_path: Path) -> None:
    plan = _make_plan()
    snapshot = plan.recipe_snapshots[0]
    snapshot.recipe.status = "needs_review"
    snapshot.recipe.tool_ids = None
    snapshot.recipe.metadata.total_min = None
    snapshot.recipe.metadata.active_min = None
    snapshot.recipe.nutrition = RecipeNutrition()
    entry = plan.entries[0]
    entry.total_min = None
    entry.active_min = None
    entry.portions = None
    quote = plan.basket_quote
    quote.total_kopecks = None
    quote.budget_status = "unknown"
    quote.missing = [4]
    quote.home_confirmation_pending = True
    quote.home_items[0].confirmed_for_qty = None
    quote.home_items[0].confirmation_status = "pending"
    draft = MenuDraft(
        request_snapshot=plan.request_snapshot, entries=[entry], recipe_snapshots=[snapshot],
        price_snapshot=plan.price_snapshot, quote=quote,
        validation=ValidationResult(
            ok=False, issues=[ValidationIssue(code="missing_price", message="Неизвестна цена яблок")],
        ),
    )
    text = _pdf_text(render_pdf(draft, tmp_path / "draft.pdf"))
    assert "Черновик, расчёт не подтверждён" in text
    assert "Сумма покупки неизвестно" in text
    assert "Известная часть 499.95 ₽" in text
    assert "Фактическое превышение неизвестно" in text
    assert "Пустой слот" not in text
    assert "Приём пищи не заполнен" in text
    assert "Пн 07.12.2026 неизвестно неизвестно" in text
    assert "Инструменты: неизвестны" in text
    assert "Время: неизвестно; активно: неизвестно" in text
    assert "КБЖУ на 100 г готового блюда: неизвестно" in text
    assert "КБЖУ на стандартную порцию: неизвестно" in text
    assert "Соль 37,5 г ожидает подтверждения" in text
    assert "Яблоки нет применимой цены" in text
    assert "missing_price: Неизвестна цена яблок" in text
    assert "None" not in text
    assert "Проверка ограничений выполнены" not in text


def test_draft_without_quote_preserves_unknown_totals() -> None:
    draft = MenuDraft(request_snapshot=_make_plan().request_snapshot)
    text = render_text(draft)
    # Без котировки ценовых строк в отчёте вообще нет — ни сумм, ни нулей.
    assert "Сумма покупки" not in text
    assert "Известная часть" not in text
    assert "Лимит с резервом" not in text
    assert "₽" not in text
    # Неизвестные порции и калории черновика по-прежнему видны как неизвестные.
    assert "Вт 08.12.2026 | неизвестно | неизвестно" in text


def test_daily_calories_require_each_members_portion_only_that_day() -> None:
    plan = _make_plan()
    assert plan.entries[0].portions is not None
    plan.entries[0].portions = plan.entries[0].portions[:1]
    draft = MenuDraft(
        request_snapshot=plan.request_snapshot, entries=plan.entries,
        recipe_snapshots=plan.recipe_snapshots,
    )
    text = render_text(draft)
    assert "Пн 07.12.2026 | 2000 ккал (+11,1%) | неизвестно" in text
    assert "Вт 08.12.2026 | 1800 ккал (+0%) | 2400 ккал (+0%)" in text


def test_report_preserves_quote_totals_and_exact_observation_reference() -> None:
    plan = _make_plan()
    plan.basket_quote.total_kopecks = 12345
    plan.basket_quote.known_total_kopecks = 12000
    plan.basket_quote.items[0].observation_id = "observation-absent-from-snapshot"
    draft = MenuDraft(
        request_snapshot=plan.request_snapshot, recipe_snapshots=plan.recipe_snapshots,
        price_snapshot=plan.price_snapshot, quote=plan.basket_quote,
    )
    text = render_text(draft)
    assert "Сумма покупки: 123.45 ₽" in text
    assert "Известная часть: 120.00 ₽" in text
    assert "Источник, дата, применимость карты и условия: неизвестны" in text
    assert "Источник: mcp" not in text


def test_reserve_and_validation_not_invented() -> None:
    plan = _make_plan()
    plan.request_snapshot.budget_kopecks = 45000
    plan.basket_quote.budget_kopecks = 45000
    plan.basket_quote.limit_kopecks = 51750
    plan.basket_quote.budget_status = "within_allowance"
    plan.basket_quote.overrun_kopecks = 4995
    plan.validation = ValidationResult(
        ok=False, issues=[ValidationIssue(code="empty_slot", message="Не заполнен ужин понедельника")],
    )
    text = render_text(plan)
    assert "Исходный бюджет: 450.00 ₽" in text
    assert "Размер резерва: 67.50 ₽" in text
    assert "Лимит с резервом: 517.50 ₽" in text
    assert "Фактическое превышение: 49.95 ₽" in text
    assert "Причина использования резерва: не указана в снимке" in text
    assert "Проверка ограничений: не выполнены" in text
    assert "empty_slot: Не заполнен ужин понедельника" in text
    plan.provenance.budget_search_attempted = True
    plan.provenance.budget_search_outcome = "not_found"
    plan.provenance.reserve_reason = "В ограниченном поиске до бюджета меню не найдено."
    traced = render_text(plan)
    assert "Поиск до исходного бюджета: выполнялся" in traced
    assert "Причина использования резерва: В ограниченном поиске до бюджета меню не найдено." in traced


def test_report_ignores_live_data(tmp_path: Path) -> None:
    """Изменение живого каталога не влияет: рендер идёт только из снимка."""
    live = _make_plan()
    snapshot = deepcopy(live)
    before = render_text(snapshot)
    live.recipe_snapshots[0].recipe.title_ru = "Другое название"
    live.recipe_snapshots[0].ingredients[2].name = "Живая соль"
    live.price_snapshot.observations[0].price_kopecks = 1
    live.basket_quote.total_kopecks = 1
    assert render_text(snapshot) == before
    pdf = _pdf_text(render_pdf(snapshot, tmp_path / "immutable.pdf"))
    assert "Каша овсяная" in pdf and "Соль 37,5 г" in pdf
    assert "499.95 ₽" in pdf
    assert "Другое название" not in pdf and "Живая соль" not in pdf
    html = render_html(snapshot)
    assert "499.95 ₽" in html and "Аня: 2 порции, 800 г, 800 ккал" in html


@pytest.mark.parametrize("is_demo", [True, False], ids=["historical-demo", "real-recipe"])
def test_report_recipe_instructions_match_snapshot_kind(tmp_path: Path, is_demo: bool) -> None:
    plan = _make_plan()
    recipe = plan.recipe_snapshots[0].recipe
    if is_demo:
        recipe.source.source_id = f"demo-{recipe.id}"
    demo_steps = [
        "Подготовьте ингредиенты из таблицы",
        "Готовьте до готовности по рецептуре",
    ]
    real_steps = ["Доведите воду до кипения.", "Варите овсянку 15 минут на слабом огне."]
    recipe.steps = demo_steps if is_demo else real_steps
    before = deepcopy(plan)
    warning = (
        "Демонстрационное блюдо — не для приготовления. "
        "Рассчитайте новое меню из реальных рецептов."
    )

    outputs = [
        render_text(plan),
        render_html(plan),
        _pdf_text(render_pdf(plan, tmp_path / f"recipe-{is_demo}.pdf")),
    ]

    for output in outputs:
        if is_demo:
            assert warning in output
            for step in demo_steps:
                assert step not in output
        else:
            assert warning not in output
            for step in real_steps:
                assert step in output
        assert recipe.source.name in output
        assert recipe.source.source_id in output
        if recipe.source.url:
            assert recipe.source.url in output
    assert plan == before


def test_long_cards_repeat_heading_and_named_grid_survives_summary_overflow(tmp_path: Path) -> None:
    plan = _make_plan(long_steps=True)
    plan.validation.issues = [
        ValidationIssue(code=f"note_{index}", message="Проверены ограничения синтетического меню.")
        for index in range(35)
    ]
    target = render_pdf(plan, tmp_path / "long.pdf")
    with pymupdf.open(target) as document:  # type: ignore[no-untyped-call]
        grid_pages = [page for page in document if "Сетка меню" in page.get_text()]
        assert grid_pages and grid_pages[0].number > 1
        assert all(page.rect.width > page.rect.height for page in grid_pages)
        recipe_pages = [page for page in document if "Этап " in page.get_text()]
        assert len(recipe_pages) >= 2
        assert all("Каша овсяная" in page.get_text() for page in recipe_pages)
        assert "Этап 24:" in " ".join(page.get_text() for page in document)
        assert all(len(page.get_text().split()) > 10 for page in document)


def test_pdf_uses_human_labels_and_singular_days(tmp_path: Path) -> None:
    """E2E-19/E2E-24: «Версия меню», «Что не покупаем», «порции», отделы с заглавной."""
    plan = _make_plan()
    text = _pdf_text(render_pdf(plan, tmp_path / "cosmetic.pdf"))
    assert "Версия меню 3" in text
    assert "Ревизия" not in text
    assert "Что не покупаем" in text
    assert "Непокупные ресурсы" not in text
    assert "порц." not in text
    assert "Крупы и бакалея" in text
    assert "7 дней" in text


def test_pdf_cache_name_tracks_snapshot_revision_and_checks() -> None:
    """P1-09: имя кэша меняется с ревизией/снимком/отметками, иначе файл переиспользуется."""
    from app.services.report import (
        menu_cache_name,
        shopping_cache_name,
        shopping_checksum,
        snapshot_checksum,
    )

    plan = _make_plan()
    first = menu_cache_name(plan)
    assert first.startswith("week-2026-W50-r3-") and first.endswith(".pdf")
    assert snapshot_checksum(plan) in first
    assert menu_cache_name(plan) == first  # тот же снимок — тот же файл

    changed = _make_plan()
    changed.revision = 4
    assert menu_cache_name(changed).startswith("week-2026-W50-r4-")
    assert menu_cache_name(changed) != first

    shop = shopping_cache_name(plan, {})
    assert shop.startswith("week-2026-W50-r3-shopping-") and shop.endswith(".pdf")
    marked = shopping_cache_name(plan, {1: True})
    assert marked != shop
    assert shopping_checksum(plan, {1: True}) == shopping_checksum(plan, {1: True})
    assert shopping_checksum(plan, {}) != shopping_checksum(plan, {1: True})


def test_download_names_are_readable_russian() -> None:
    """P1-09: читаемые имена файлов для Content-Disposition (с ревизией у архивной)."""
    from app.services.report import download_name, shopping_download_name

    plan = _make_plan()
    assert download_name(plan, revision_note=False) == "Меню на неделю 07.12.2026 (ревизия 3).pdf"
    assert download_name(plan, revision_note=True) == "Меню на неделю 07.12.2026 (ревизия 3).pdf"
    assert shopping_download_name(plan) == "Список покупок на неделю 07.12.2026 (ревизия 3).pdf"
    plan.revision = 1
    assert download_name(plan) == "Меню на неделю 07.12.2026.pdf"
    assert download_name(plan, revision_note=True) == "Меню на неделю 07.12.2026 (ревизия 1).pdf"
    request = plan.request_snapshot.model_copy(update={"duration_days": 31})
    plan.request_snapshot = request
    assert download_name(plan) == "Меню на 31 день 07.12.2026.pdf"


def _plan_with_varied_quote() -> MenuPlan:
    """Снимок с разными отделами и дробными количествами для проверки PDF покупок."""
    plan = _make_plan()
    plan.recipe_snapshots[0].ingredients.update({
        5: make_ingredient(id=5, name="Молоко", unit="ml", department="молочные-яйца"),
        6: make_ingredient(id=6, name="Яйца", unit="pcs", department="прочее"),
        7: make_ingredient(id=7, name="Кумин молотый", unit="ml", department="бакалея"),
        8: make_ingredient(id=8, name="Яблоко", unit="g", department="овощи-фрукты"),
    })
    extra = [
        QuoteItem(
            ingredient_id=6, sku="206", name="Яйца", department="прочее", unit="pcs",
            needed_qty=Decimal("9"), purchase_qty=Decimal("9.75"), package_count=1,
            sale_kind="weighed", leftover_qty=Decimal("0.75"), cost_kopecks=12000,
            price_kind="manual",
        ),
        QuoteItem(
            ingredient_id=8, sku="208", name="Яблоко", department="овощи-фрукты", unit="g",
            needed_qty=Decimal("350"), purchase_qty=Decimal("361.12"), package_count=1,
            sale_kind="weighed", leftover_qty=Decimal("11.12"), cost_kopecks=5000,
            price_kind="manual",
        ),
        QuoteItem(
            ingredient_id=5, sku="205", name="Молоко", department="молочные-яйца", unit="ml",
            needed_qty=Decimal("1000"), purchase_qty=Decimal("1055.25"), package_count=1,
            sale_kind="weighed", leftover_qty=Decimal("44.75"), cost_kopecks=8000,
            price_kind="manual",
        ),
        QuoteItem(
            ingredient_id=7, sku="207", name="Кумин молотый", department="бакалея", unit="ml",
            needed_qty=Decimal("5"), purchase_qty=Decimal("6.33"), package_count=1,
            sale_kind="weighed", leftover_qty=Decimal("1.33"), cost_kopecks=3000,
            price_kind="manual",
        ),
    ]
    assert plan.basket_quote is not None
    plan.basket_quote.items = [*extra, *plan.basket_quote.items]
    return plan


def test_shopping_pdf_matches_web_quantities_departments_and_date(tmp_path: Path) -> None:
    """P1-03: список покупок в PDF как в вебе: shop_quantity, отделы и дата старта."""
    from app.services.report import render_shopping_html, render_shopping_pdf

    plan = _plan_with_varied_quote()
    html = render_shopping_html(plan, {})
    assert "Покупки к меню с" in html and "07.12.2026" in html
    assert "06.12.2026" not in html and "Дата покупки" not in html
    assert "Овощи и фрукты" in html
    assert "Молочные продукты и яйца" in html
    assert "Крупы и бакалея" in html
    assert ">Бакалея<" not in html and "Молочные-яйца" not in html

    labels = ("Овощи и фрукты", "Молочные продукты и яйца", "Крупы и бакалея", "Прочее")
    positions = [html.index(f"<h2>{label}</h2>") for label in labels]
    assert positions == sorted(positions), "отделы должны идти в порядке веба"

    for expected in ("365\u00a0г", "1\u00a0060\u00a0мл", "10\u00a0шт.", "≈ 1 упаковка"):
        assert expected in html, expected
    for old in ("9,75\u00a0шт.", "1,46", "41,25", "361,12"):
        assert old not in html, old

    text = _pdf_text(render_shopping_pdf(plan, tmp_path / "shopping.pdf", {}))
    assert "Покупки к меню с 07.12.2026" in text
    assert "06.12.2026" not in text and "Дата покупки" not in text
    assert "365 г" in text and "1 060 мл" in text and "10 шт." in text
    assert "≈ 1 упаковка" in text
    assert "9,75 шт." not in text and "361,12" not in text
    assert [text.index(label) for label in labels] == sorted(text.index(label) for label in labels)


def test_shopping_pdf_uses_print_checkboxes(tmp_path: Path) -> None:
    """P1-03: в колонке «Куплено» — квадратики ☐/☑, а не «да/нет»."""
    from app.services.report import render_shopping_html, render_shopping_pdf

    plan = _plan_with_varied_quote()
    html = render_shopping_html(plan, {})
    assert "<td>☐</td>" in html
    assert ">да<" not in html and ">нет<" not in html
    checked_html = render_shopping_html(plan, {1: True})
    assert "<td>☑</td>" in checked_html

    text = _pdf_text(render_shopping_pdf(plan, tmp_path / "shopping.pdf", {}))
    assert "☐" in text and "Куплено" in text
    assert " да " not in f" {text} "


def test_pdf_cache_name_changes_with_render_format_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """P1-03: версия формата рендера входит в хэш кэша PDF."""
    from app.services.report import menu_cache_name, shopping_cache_name
    from app.services.report import renderer as report_renderer

    plan = _make_plan()
    before_menu = menu_cache_name(plan)
    before_shopping = shopping_cache_name(plan, {})
    monkeypatch.setattr(report_renderer, "PDF_FORMAT_VERSION", "test-next")
    assert menu_cache_name(plan) != before_menu
    assert shopping_cache_name(plan, {}) != before_shopping
