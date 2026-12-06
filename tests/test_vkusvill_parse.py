"""Разбор карточки рецепта ВкусВилл на синтетическом HTML (политика 11 §4)."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from tools.vkusvill.models import SectionRef, Timing
from tools.vkusvill.parse import card_links, parse_pager_max, parse_recipe

URL = "https://vkusvill.ru/media/recipes/stir-fray.html"
SECTION = SectionRef(slug="mnogobelka", title="Много белка",
                     url="https://vkusvill.ru/media/recipes/mnogobelka/")
NOW = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)

_DESCRIPTION = ("Стир-фрай — быстрая обжарка ингредиентов на сильном огне.\n"
                "Итоговое время 15 минут.")


def _jsonld_recipe(**kw: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "@id": URL,
        "name": "Стир-фрай с&nbsp;креветками",
        "description": _DESCRIPTION.replace("\n", "<br><br>"),
        "recipeYield": "4",
        "recipeIngredient": ["Креветки очищ.: 600 г", "Соль: по&nbsp;вкусу"],
        "recipeInstructions": [
            {"@type": "HowToStep", "name": "Шаг 1 / 2", "text": "Обжарьте креветки."},
            {"@type": "HowToStep", "name": "Шаг 2 / 2", "text": "Посолите."},
        ],
        "image": "https://vkusvill.ru/upload/resize/1/recipe_588x409x90_c.jpg",
        "prepTime": "PT15M",
        "cookTime": "P",
        "totalTime": "PT15M",
        "nutrition": {
            "@type": "NutritionInformation",
            "calories": "113.5 ккал",
            "proteinContent": "11.7 г",
            "fatContent": "5.6 г",
            "carbohydrateContent": "4 г",
        },
        "recipeCategory": "Азиатская кухня",
        "aggregateRating": {"@type": "AggregateRating", "ratingValue": 5, "ratingCount": 1},
        "datePublished": "2026-11-30T10:00:21+03:00",
    }
    payload.update(kw)
    return payload


def _crumbs() -> dict[str, Any]:
    return {
        "@context": "https://schema.org/",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Журнал Щи"},
            {"@type": "ListItem", "position": 2, "name": "Рецепты"},
            {"@type": "ListItem", "position": 3, "name": "Азиатская кухня"},
            {"@type": "ListItem", "position": 4, "name": "Стир-фрай с креветками"},
        ],
    }


def _ingredients_block() -> str:
    return (
        '<div class="VM_RecipeRightBlock _desktop js-media-ingredients-list">'
        '<div class="VM_RecipeRightBlock__Items">'
        '<div class="VM_RecipeRightBlock__Item js-media-ingredients-list__item">'
        '<div class="VM_RecipeRightBlock__ItemName">Креветки очищ.</div>'
        '<div class="VM_RecipeRightBlock__ItemValue js-vm-recipe-ingredient-quantity"'
        ' data-base-quantity="600 г">600 г</div></div>'
        '<div class="VM_RecipeRightBlock__Item js-media-ingredients-list__item">'
        '<div class="VM_RecipeRightBlock__ItemName">Соль</div>'
        '<div class="VM_RecipeRightBlock__ItemValue js-vm-recipe-ingredient-quantity"'
        ' data-base-quantity="по вкусу">по&nbsp;вкусу</div></div>'
        "</div></div>"
    )


def _quantities_widget(portions: str = "4", unit: str = "порции") -> str:
    return (
        '<div class="VM_RecipeRightBlock__Quantity js-vm-recipe-quantity">'
        f'<input class="js-vm-recipe-quantity-input" value="{portions}"'
        f' data-base-portions="{portions}">'
        f'<div class="js-vm-recipe-quantity-text">{unit}</div></div>'
    )


def _page(*, yield_value: str = "4", with_widget: bool = True,
          with_html_ingredients: bool = True, with_captcha: bool = False) -> str:
    recipe = _jsonld_recipe(recipeYield=yield_value)
    parts = [
        "<!DOCTYPE html><html><head>",
        f'<script type="application/ld+json">{json.dumps(_crumbs(), ensure_ascii=False)}</script>',
        f'<script type="application/ld+json">{json.dumps(recipe, ensure_ascii=False)}</script>',
        "</head><body>",
    ]
    if with_captcha:
        parts.append('<div id="captcha-container"></div>')
    parts.append('<div class="VM_Recipe js-vm-detail-content" data-id="1">')
    parts.append('<div data-recipe-id="5806502"></div>')
    if with_html_ingredients:
        parts.append(_ingredients_block())
    if with_widget:
        parts.append(_quantities_widget())
    parts.append(
        '<div class="VM_RecipeLinks">'
        '<a href="/media/recipes/goryachee/" class="VM_RecipeLinks__Item VM_Link">Горячее</a>'
        '<a href="/media/recipes/mnogobelka/" class="VM_RecipeLinks__Item VM_Link">Много белка</a>'
        "</div>"
    )
    parts.append(
        '<div class="VM_DetailTags"><div class="VM_Chips"><ul class="VM_Chips__List">'
        '<li class="VM_Chips__Item">'
        '<a href="/media/tags/gotovim/" class="VM_ChipsItem js-vm-detail-tag-btn">'
        '<div class="VM_ChipsItem__Text">Готовим</div></a></li></ul></div></div>'
    )
    parts.append("</div></body></html>")
    return "".join(parts)


def _parse(html: str):
    return parse_recipe(html, url=URL, section=SECTION, fetched_at=NOW, content_hash="sha256:x")


def test_parses_core_fields_from_jsonld() -> None:
    recipe = _parse(_page())
    assert recipe is not None
    assert recipe.title == "Стир-фрай с креветками"
    assert recipe.description.startswith("Стир-фрай")
    assert "<br>" not in recipe.description
    assert recipe.source_id == "5806502"
    assert recipe.slug == "stir-fray"
    assert recipe.timing == Timing(prep_min=15, cook_min=None, total_min=15)
    assert recipe.servings.base == "4"
    assert recipe.servings.unit_text == "порции"
    assert recipe.image is not None
    assert recipe.image.source_url == "https://vkusvill.ru/upload/resize/1/recipe_588x409x90_c.jpg"
    assert recipe.image.local_path is None
    assert recipe.rating is not None and recipe.rating.value == "5" and recipe.rating.count == 1


def test_steps_are_numbered_in_order() -> None:
    recipe = _parse(_page())
    assert recipe is not None
    assert [step.number for step in recipe.steps] == [1, 2]
    assert recipe.steps[0].text == "Обжарьте креветки."


def test_range_servings_set_min_max_and_issue() -> None:
    recipe = _parse(_page(yield_value="3–4", with_widget=False))
    assert recipe is not None
    assert (recipe.servings.min, recipe.servings.max, recipe.servings.base) == ("3", "4", None)
    assert any(issue.startswith("servings_range") for issue in recipe.issues)


def test_hyphen_range_is_supported() -> None:
    recipe = _parse(_page(yield_value="2-3", with_widget=False))
    assert recipe is not None
    assert (recipe.servings.min, recipe.servings.max) == ("2", "3")


def test_html_ingredients_win_and_mobile_copy_is_dropped() -> None:
    html = _page().replace(_ingredients_block(), _ingredients_block() + _ingredients_block())
    recipe = _parse(html)
    assert recipe is not None
    assert [item.name for item in recipe.ingredients] == ["Креветки очищ.", "Соль"]
    assert recipe.ingredients[0].quantity == "600"
    assert recipe.ingredients[0].unit == "г"
    assert recipe.ingredients[1].quantity_text == "по вкусу"
    assert recipe.ingredients[1].quantity is None


def test_jsonld_fallback_when_html_block_absent() -> None:
    recipe = _parse(_page(with_html_ingredients=False))
    assert recipe is not None
    assert [item.name for item in recipe.ingredients] == ["Креветки очищ.", "Соль"]
    assert recipe.ingredients[0].quantity == "600"
    assert "ingredients_from_jsonld" in recipe.issues


def test_ingredient_count_mismatch_reported() -> None:
    html = _page().replace(
        '<div class="VM_RecipeRightBlock__Item js-media-ingredients-list__item">'
        '<div class="VM_RecipeRightBlock__ItemName">Соль</div>'
        '<div class="VM_RecipeRightBlock__ItemValue js-vm-recipe-ingredient-quantity"'
        ' data-base-quantity="по вкусу">по&nbsp;вкусу</div></div>',
        "",
    )
    recipe = _parse(html)
    assert recipe is not None
    assert any(issue.startswith("ingredients_count_mismatch") for issue in recipe.issues)


def test_collections_and_breadcrumbs() -> None:
    recipe = _parse(_page())
    assert recipe is not None
    assert [tag.name for tag in recipe.tags.collections] == ["Горячее", "Много белка"]
    assert recipe.tags.collections[0].url == "https://vkusvill.ru/media/recipes/goryachee/"
    assert recipe.tags.breadcrumbs == ["Рецепты", "Азиатская кухня"]
    assert recipe.tags.category == "Азиатская кухня"
    assert [tag.name for tag in recipe.tags.site] == ["Готовим"]
    assert recipe.tags.all == ["Готовим", "Азиатская кухня", "Горячее", "Много белка"]


def test_nutrition_source_text_kept() -> None:
    recipe = _parse(_page())
    assert recipe is not None
    assert recipe.nutrition.calories_kcal == "113.5"
    assert recipe.nutrition.protein_g == "11.7"
    assert recipe.nutrition.fiber_g is None
    assert recipe.nutrition.source_text.calories == "113.5 ккал"
    assert recipe.nutrition.source_text.fiber is None


def test_nutrition_html_fallback() -> None:
    recipe = _jsonld_recipe()
    del recipe["nutrition"]
    html = _page().replace(
        json.dumps(_jsonld_recipe(), ensure_ascii=False),
        json.dumps(recipe, ensure_ascii=False),
    ).replace(
        '<div class="VM_RecipeLinks">',
        '<div class="VM_RecipeRightBlock"><h3>Пищевая ценность на&nbsp;100 г</h3>'
        '<div class="VM_RecipeRightBlock__Items">'
        '<div class="VM_RecipeRightBlock__Item"><div class="VM_RecipeRightBlock__ItemName">'
        "Калории</div><div class=\"VM_RecipeRightBlock__ItemValue\">113.5 kcal</div></div>"
        '<div class="VM_RecipeRightBlock__Item"><div class="VM_RecipeRightBlock__ItemName">'
        "Белки</div><div class=\"VM_RecipeRightBlock__ItemValue\">11.7 г</div></div>"
        "</div></div>"
        '<div class="VM_RecipeLinks">',
    )
    parsed = _parse(html)
    assert parsed is not None
    assert parsed.nutrition.calories_kcal == "113.5"
    assert parsed.nutrition.protein_g == "11.7"
    assert "nutrition_from_html" in parsed.issues


def test_page_without_recipe_jsonld_returns_none() -> None:
    assert parse_recipe("<html><body>статья</body></html>", url=URL, section=SECTION,
                        fetched_at=NOW, content_hash="h") is None


def test_broken_jsonld_block_is_skipped() -> None:
    html = _page().replace(
        '<script type="application/ld+json">{"@context"',
        '<script type="application/ld+json">{"broken"', 1,
    )
    recipe = _parse(html)
    assert recipe is not None


def test_pager_max_from_last_number_link() -> None:
    html = ('<a data-page="17" href="/media/recipes/mnogobelka/?PAGEN_1=17">...</a>'
            '<a data-page="28" href="/media/recipes/mnogobelka/?PAGEN_1=28">28</a>')
    assert parse_pager_max(html) == 28


def test_pager_missing_raises() -> None:
    with pytest.raises(ValueError, match="пейджер"):
        parse_pager_max("<html>нет пейджера</html>")


def test_card_links_deduplicated_and_absolute() -> None:
    html = ('<a class="VM_MediaTizer__Url" href="/media/recipes/a.html"></a>'
            '<a class="VM_MediaTizer__Url" href="/media/recipes/a.html"></a>'
            '<a class="VM_MediaTizer__Url" href="/media/journal/post.html"></a>')
    assert card_links(html) == [
        "https://vkusvill.ru/media/recipes/a.html",
        "https://vkusvill.ru/media/journal/post.html",
    ]
