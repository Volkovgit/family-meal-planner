"""Scoped-оценки в браузере: обед и ужин не перекрывают друг друга."""
from __future__ import annotations

import re

import pytest

pytestmark = pytest.mark.e2e
playwright = pytest.importorskip("playwright.sync_api")
expect = playwright.expect


def _counts(page) -> tuple[int, int]:
    text = page.locator('p.small[role="status"]').first.inner_text()
    liked = int(re.search(r"❤️\s*(\d+)", text).group(1))  # type: ignore[union-attr]
    disliked = int(re.search(r"👎\s*(\d+)", text).group(1))  # type: ignore[union-attr]
    return liked, disliked


def _like_form(page):
    return page.locator('form[action="/feedback/vote"]').filter(
        has=page.locator('input[name="verdict"][value="like"]')
    )


def _recipe_id(page) -> int:
    return int(_like_form(page).locator('input[name="recipe_id"]').input_value())


def test_obed_and_uzhin_keep_independent_verdicts(page, steps, e2e_base_url: str) -> None:
    page.goto(f"{e2e_base_url}/feedback?meal=obed")
    expect(page.locator("h1")).to_have_text("Что вам нравится?")
    expect(page.locator('input[name="meal_slot"]').first).to_have_value("obed")
    assert _counts(page) == (0, 0)
    recipe_obed = _recipe_id(page)
    steps.shot("obed-before")

    _like_form(page).locator("button").click()
    page.wait_for_url(re.compile(r"/feedback\?meal=obed"))
    page.reload()
    assert _counts(page) == (1, 0)
    next_recipe = _recipe_id(page)
    assert next_recipe != recipe_obed
    steps.shot("obed-after")

    # Тот же рецепт в ужине пока не оценён, счётчик ужина свой.
    page.goto(f"{e2e_base_url}/feedback?meal=uzhin&recipe={recipe_obed}")
    expect(page.locator('input[name="meal_slot"]').first).to_have_value("uzhin")
    expect(page.locator(".feedback-card")).not_to_contain_text("Ваша оценка")
    assert _counts(page) == (0, 0)

    recipe_uzhin = next_recipe
    page.goto(f"{e2e_base_url}/feedback?meal=uzhin&recipe={recipe_uzhin}")
    assert _counts(page) == (0, 0)
    steps.shot("uzhin-before")
    _like_form(page).locator("button").click()
    page.wait_for_url(re.compile(r"/feedback\?meal=uzhin"))
    page.reload()
    assert _counts(page) == (1, 0)
    steps.shot("uzhin-after")

    page.goto(f"{e2e_base_url}/feedback?meal=obed")
    assert _counts(page) == (1, 0)
    page.goto(f"{e2e_base_url}/feedback?meal=uzhin")
    assert _counts(page) == (1, 0)

    page.goto(f"{e2e_base_url}/feedback?meal=obed&recipe={recipe_obed}")
    expect(page.locator(".feedback-card")).to_contain_text(
        "Ваша оценка для этого приёма: нравится"
    )
    page.goto(f"{e2e_base_url}/feedback?meal=uzhin&recipe={recipe_uzhin}")
    expect(page.locator(".feedback-card")).to_contain_text(
        "Ваша оценка для этого приёма: нравится"
    )
    page.goto(f"{e2e_base_url}/feedback?meal=uzhin&recipe={recipe_obed}")
    expect(page.locator(".feedback-card")).not_to_contain_text("Ваша оценка")
    page.goto(f"{e2e_base_url}/feedback?meal=obed&recipe={recipe_uzhin}")
    expect(page.locator(".feedback-card")).not_to_contain_text("Ваша оценка")
    steps.shot("scoped-labels")
