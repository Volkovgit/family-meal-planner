"""Полный пользовательский путь: старт → меню → покупки → PDF → оценки → 404."""
from __future__ import annotations

import re
from pathlib import Path

import pymupdf
import pytest

pytestmark = pytest.mark.e2e
playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect

DURATION_DAYS = 7
SNACKS_PER_DAY = 1
MAIN_MEALS_PER_DAY = 3
SLOTS_PER_DAY = MAIN_MEALS_PER_DAY + SNACKS_PER_DAY
EXPECTED_SLOTS = DURATION_DAYS * SLOTS_PER_DAY
SLOT_SPECS = (
    ("zavtrak", 0), ("obed", 0), ("uzhin", 0),
    *tuple(("perekus", index) for index in range(SNACKS_PER_DAY)),
)
assert len(SLOT_SPECS) == SLOTS_PER_DAY


def _feedback_counts(page: object) -> tuple[int, int]:
    text = page.locator('p.small[role="status"]').first.inner_text()  # type: ignore[attr-defined]
    liked = int(re.search(r"❤️\s*(\d+)", text).group(1))  # type: ignore[union-attr]
    disliked = int(re.search(r"👎\s*(\d+)", text).group(1))  # type: ignore[union-attr]
    return liked, disliked


def _download(page: object, link: object, target: Path) -> Path:
    with page.expect_download() as info:  # type: ignore[attr-defined]
        link.click()  # type: ignore[attr-defined]
    target.parent.mkdir(parents=True, exist_ok=True)
    info.value.save_as(target)
    return target


def _pdf_text(path: Path) -> tuple[int, str]:
    with pymupdf.open(path) as document:  # type: ignore[no-untyped-call]
        pages = document.page_count
        text = " ".join(page.get_text() for page in document)
    return pages, re.sub(r"\s+", " ", text)


def test_quick_flow_with_visual_steps(page, steps, e2e_base_url: str, e2e_server) -> None:
    page.goto(f"{e2e_base_url}/start?mode=advanced")
    expect(page).to_have_title(re.compile("Составить меню"))
    expect(page.locator('form[method="post"][action="/start"]')).to_be_visible()
    steps.shot("start")

    # /start подставляет участников из профиля семьи (Аня и Борис).
    member_rows = page.locator("#members .member-row")
    expect(member_rows).to_have_count(2)
    member_rows.nth(0).locator('input[name="member_label"]').fill("Аня")
    member_rows.nth(0).locator('input[name="member_kcal"]').fill("1800")
    member_rows.nth(1).locator('input[name="member_label"]').fill("Борис")
    member_rows.nth(1).locator('input[name="member_kcal"]').fill("2400")

    page.locator('input[name="duration_days"][value="7"]').check()
    page.locator('input[name="add_snacks"]').check()
    page.locator('select[name="snacks_per_day"]').select_option(str(SNACKS_PER_DAY))
    steps.shot("start-filled")

    page.locator('form[method="post"][action="/start"] .actions button').click()
    page.wait_for_url(re.compile(r"/menu\?id=\d+"))
    plan_id = int(re.search(r"id=(\d+)", page.url).group(1))  # type: ignore[union-attr]

    slots = page.locator("article.meal-slot")
    expect(slots).to_have_count(EXPECTED_SLOTS)
    expect(page.locator(".week-grid").first).to_have_attribute(
        "data-slot-count", str(EXPECTED_SLOTS)
    )
    expect(page.locator("article.meal-slot.missing-slot")).to_have_count(0)

    expected_attributes = {
        (str(day), meal, str(index))
        for day in range(DURATION_DAYS)
        for meal, index in SLOT_SPECS
    }
    actual_attributes = {
        (day, meal, index)
        for day, meal, index in slots.evaluate_all(
            "els => els.map(e => [e.dataset.day, e.dataset.meal, e.dataset.mealIndex])"
        )
    }
    assert actual_attributes == expected_attributes
    snack_slots = page.locator('article.meal-slot[data-meal="perekus"]')
    expect(snack_slots).to_have_count(DURATION_DAYS * SNACKS_PER_DAY)
    for index in range(SNACKS_PER_DAY):
        expect(
            page.locator(f'article.meal-slot[data-meal="perekus"][data-meal-index="{index}"]')
        ).to_have_count(DURATION_DAYS)
        expect(page.get_by_role(
            "heading", name=re.compile(rf"^Перекус {index + 1}$"),
        )).to_have_count(DURATION_DAYS)
    steps.shot("menu")

    # Покупки: галочка сохраняется после перезагрузки.
    page.goto(f"{e2e_base_url}/shopping?id={plan_id}")
    shopping_items = page.locator(".shopping-item")
    expect(shopping_items.first).to_be_visible()
    steps.shot("shopping")
    first_form = shopping_items.first.locator('form[action="/shopping/check"]')
    expect(first_form.locator('input[name="bought"]')).not_to_be_checked()
    first_form.locator('input[name="bought"]').check()
    expect(page.locator("[data-shopping-status]")).to_have_attribute("data-shopping-saved", "1")
    page.reload()
    expect(page.locator(".shopping-item.is-bought")).to_have_count(1)
    steps.shot("shopping-bought")

    # Принятое меню: сетка и доступ к PDF.
    page.goto(f"{e2e_base_url}/plan?id={plan_id}")
    expect(page.locator("h1")).to_contain_text("Меню")
    expect(page.locator("article.meal-slot")).to_have_count(EXPECTED_SLOTS)
    steps.shot("plan")

    menu_pdf = _download(
        page, page.locator(f'a[href="/pdf?id={plan_id}"]'),
        e2e_server.reports_dir / "downloads" / "menu.pdf",
    )
    assert menu_pdf.read_bytes().startswith(b"%PDF")
    menu_pages, menu_text = _pdf_text(menu_pdf)
    assert menu_pages >= 1
    assert "Перекус" in menu_text

    page.goto(f"{e2e_base_url}/shopping?id={plan_id}")
    shopping_pdf = _download(
        page,
        page.locator(f'a[href="/shopping/pdf?id={plan_id}"]'),
        e2e_server.reports_dir / "downloads" / "shopping.pdf",
    )
    assert shopping_pdf.read_bytes().startswith(b"%PDF")
    shopping_pages, _ = _pdf_text(shopping_pdf)
    assert shopping_pages >= 1

    # Оценка в общем слоте: счётчик растёт и сохраняется после reload.
    page.goto(f"{e2e_base_url}/feedback?meal=obed")
    expect(page.locator("h1")).to_have_text("Оценки блюд")
    steps.shot("feedback")
    assert _feedback_counts(page) == (0, 0)
    like_form = page.locator('form[action="/feedback/vote"]').filter(
        has=page.locator('input[name="verdict"][value="like"]')
    )
    liked_recipe_id = int(like_form.locator('input[name="recipe_id"]').input_value())
    like_form.locator("button").click()
    page.wait_for_url(re.compile(r"/feedback"))
    page.reload()
    assert _feedback_counts(page) == (1, 0)
    steps.shot("feedback-liked")

    page.goto(f"{e2e_base_url}/feedback?meal=obed&recipe={liked_recipe_id}")
    expect(page.locator(".feedback-card")).to_contain_text(
        "Ваша оценка для этого приёма: нравится"
    )

    response = page.goto(f"{e2e_base_url}/no-such-page")
    assert response is not None and response.status == 404
    expect(page.locator("h1")).to_have_text("Не найдено")
    steps.shot("not-found")
