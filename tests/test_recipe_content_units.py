"""Контент карточки рецепта: °F→°C, неметрические меры, редакторские ремарки и удобные единицы (P2-11)."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services.contracts import (
    Ingredient,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    SourceRef,
)
from app.services.recipes.importer import (
    normalize_ingredient_name,
    normalize_recipe_steps,
    normalize_step_text,
)
from app.web.routes import pages
from tests.test_recipe_allergens_ui import _ingredient, _recipe
from tests.test_recipe_allergens_ui import client as client


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Разогрейте духовку до 375 °F (около 191 °C).", "Разогрейте духовку до 191\u00a0°C."),
        ("Разогрейте духовку до 180 °C / 350 °F.", "Разогрейте духовку до 180\u00a0°C."),
        ("Температура должна достигнуть 165 °F.", "Температура должна достигнуть 74\u00a0°C."),
        ("Разогрейте духовку до 450 °F.", "Разогрейте духовку до 232\u00a0°C."),
    ],
)
def test_fahrenheit_converted_to_celsius_with_rounding(raw: str, expected: str) -> None:
    assert normalize_step_text(raw) == expected


def test_quarts_inches_and_fractions_converted() -> None:
    assert "примерно 1,9 (литра)" in normalize_step_text(
        "Переложите в форму вместимостью 2 американские кварты."
    )
    assert "примерно 2,4–2,8 (литра)" in normalize_step_text(
        "Форма вместимостью 2,5–3 американские кварты."
    )
    assert "примерно 0,95 (литра)" in normalize_step_text("Кастрюля объёмом 1 кварта.")
    assert "23 × 33 см" in normalize_step_text("Форма 9 × 13 дюймов.")
    assert "25,4 см" in normalize_step_text("Сковорода диаметром 10 дюймов.")
    assert "около 6 мм" in normalize_step_text("Ломтики толщиной четверть дюйма.")
    assert "5,1 см" in normalize_step_text("Кусочки размером 2 дюйма.")


def test_editorial_notes_removed_but_instructions_kept() -> None:
    assert normalize_step_text(
        "Отдельно смешайте муку и сахар. Ненормированная щепотка корицы редакторски исключена. "
        "Всыпьте сухую смесь в жидкую."
    ) == "Отдельно смешайте муку и сахар. Всыпьте сухую смесь в жидкую."
    assert normalize_step_text(
        "Обжарьте фарш с луком до подрумянивания; слейте жир. "
        "Ориентир источника для электрической сковороды — 350 °F."
    ) == "Обжарьте фарш с луком до подрумянивания; слейте жир."
    assert normalize_step_text(
        "Добавьте масло и травы, тщательно перемешайте. "
        "Неуточнённые соль и перец по вкусу исключены."
    ) == "Добавьте масло и травы, тщательно перемешайте."
    assert normalize_step_text(
        "Подавайте сразу. Необязательные кинза и сальса для подачи не включены."
    ) == "Подавайте сразу."
    # Инструкция в начале предложения с ремаркой не теряется.
    assert normalize_step_text(
        "Необязательное смазывание теста пропущено; взбейте яйца и вылейте на сковороду."
    ) == "Взбейте яйца и вылейте на сковороду."


def test_temperature_in_sentence_with_colon_is_not_destroyed() -> None:
    step = (
        "Запекайте 35–45 минут: внутри не должно остаться розового мяса, "
        "а термометр должен показать 165 °F."
    )
    result = normalize_step_text(step)
    assert "74\u00a0°C" in result
    assert "Запекайте 35–45 минут" in result
    assert ": внутри" in result


def test_recipe_steps_never_become_empty() -> None:
    steps = ["Ненормированная щепотка корицы редакторски исключена."]
    normalized = normalize_recipe_steps(steps)
    assert normalized == steps
    assert normalize_recipe_steps([]) == []


def test_imperial_units_in_ingredient_name_translated_with_original_kept() -> None:
    assert normalize_ingredient_name("Фасоль (банка 15 oz)") == "Фасоль (банка 15 oz ≈ 425 г)"
    assert normalize_ingredient_name("Тунец (банка 5 oz)") == "Тунец (банка 5 oz ≈ 142 г)"
    assert normalize_ingredient_name("Картофель") == "Картофель"


def _content() -> object:
    template = pages.templates.env.get_template("recipe_content.html")
    return template.module


def _make_recipe(steps: list[str] | None = None) -> Recipe:
    return Recipe(
        id=1, revision=1, status="approved", title_ru="Каша",
        source=SourceRef(name="manual", source_id="p2-11"),
        ingredients=[RecipeIngredient(ingredient_id=7, quantity=Decimal("120"), unit="ml")],
        steps=steps or ["Смешайте и подавайте."],
        base_servings=Decimal("2"),
        metadata=RecipeMetadata(),
    )


def _ingredient_entity(**over: object) -> Ingredient:
    base: dict[str, object] = dict(
        id=7, name="Мука", unit="g", department="бакалея", composition_reviewed=True,
    )
    base.update(over)
    return Ingredient(**base)


def test_ui_shows_grams_approx_ml_for_dry_product_with_density() -> None:
    recipe = _make_recipe()
    ingredients = {
        7: _ingredient_entity(
            density_g_per_ml=Decimal("0.8"), source_notes="плотность из источника",
        ),
    }
    html = str(_content().recipe_content(recipe, ingredients))  # type: ignore[attr-defined]
    assert "96\u00a0г (≈ 120\u00a0мл)" in html


def test_ui_keeps_ml_when_density_missing_or_synthetic() -> None:
    recipe = _make_recipe()
    missing = str(_content().recipe_content(  # type: ignore[attr-defined]
        recipe, {7: _ingredient_entity()},
    ))
    assert "120\u00a0мл" in missing
    assert "96\u00a0г" not in missing
    synthetic = str(_content().recipe_content(  # type: ignore[attr-defined]
        recipe,
        {7: _ingredient_entity(
            density_g_per_ml=Decimal("1"), source_notes="синтетические коэффициенты (synthetic)",
        )},
    ))
    assert "120\u00a0мл" in synthetic
    assert "120\u00a0г" not in synthetic


def test_ui_hides_editorial_notes_in_saved_snapshot() -> None:
    recipe = _make_recipe(steps=[
        "Разогрейте духовку до 350 °F. Ненормированная щепотка корицы редакторски исключена.",
        "Обжарьте фарш; слейте жир. Ориентир источника для электрической сковороды — 350 °F.",
    ])
    html = str(_content().recipe_content(  # type: ignore[attr-defined]
        recipe, {7: _ingredient_entity()},
    ))
    assert "редакторски" not in html
    assert "Ориентир источника" not in html
    assert "Разогрейте духовку до 350 °F (≈ 177 °C)." in html
    assert "Обжарьте фарш; слейте жир." in html


def test_legacy_snapshot_steps_get_metric_hints_and_drop_editorial_notes() -> None:
    content = _content()
    text = str(content.display_step(  # type: ignore[attr-defined]
        "Разогрейте духовку до 375 °F. Ненормированная соль редакторски исключена."
    ))
    assert "375 °F (≈ 191 °C)" in text
    assert "редакторски" not in text
    assert "Разогрейте духовку до 375 °F" in text
    litres = str(content.display_step(  # type: ignore[attr-defined]
        "Переложите в форму вместимостью 2 американские кварты."
    ))
    assert "2 американские кварты (≈ 1,89 л)" in litres
    no_duplicate = str(content.display_step(  # type: ignore[attr-defined]
        "Разогрейте духовку до 350 °F (около 177 °C)."
    ))
    assert no_duplicate == "Разогрейте духовку до 350 °F (около 177 °C)."
    name = str(content.ingredient_display_name(  # type: ignore[attr-defined]
        "Фасоль (банка 15 oz)"
    ))
    assert name == "Фасоль (банка 15 oz ≈ 425 г)"


def test_recipe_page_cleans_steps_and_keeps_instructions(client: TestClient) -> None:
    ingredient_id = _ingredient(
        client, "Мука", unit="g", density_g_per_ml=Decimal("0.8"),
        source_notes="плотность из источника", composition_reviewed=True,
    )
    recipe_id = _recipe(client, "Блинчики", [ingredient_id], steps=[
        "Смешайте. Необязательная петрушка исключена.",
    ])
    page = client.get(f"/recipes/{recipe_id}")
    assert page.status_code == 200
    assert "Необязательная петрушка исключена" not in page.text
    assert "Смешайте." in page.text


def test_bundle_has_no_untranslated_units_or_editorial_notes() -> None:
    import json

    payload = json.loads(Path("data/seed/acceptance-bundle.json").read_text(encoding="utf-8"))
    for recipe in payload["recipes"]:
        assert recipe["description"].strip(), recipe["title_ru"]
        for step in recipe["steps"]:
            assert "°F" not in step
            assert "редакторски" not in step.casefold()
            assert "ориентир источника для электрической сковороды" not in step.casefold()
            assert "кварт" not in step.casefold()
    names = [item["name"] for item in payload["ingredients"]]
    for name in names:
        if "oz" in name:
            assert "≈" in name, name
