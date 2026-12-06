"""Синтетические образцы каталога для разработки интерфейса.

ВНИМАНИЕ: данные не предназначены для питания и не закрывают квоту реального
каталога. Демонстрационные карточки остаются на проверке без инструкции и
не участвуют в составлении меню.

Запуск: uv run python scripts/seed_demo.py
"""
from __future__ import annotations

import argparse
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import Settings, ensure_dirs, load_settings, setup_native_libs
from app.db.migrate import initialize_database
from app.db.session import make_engine, make_session_factory, session_scope
from app.log import get_logger, setup_logging
from app.services.contracts import (
    FamilyProfile,
    Ingredient,
    LocationQuery,
    Member,
    Nutrients,
    PortionRules,
    PriceObservation,
    PurchasePolicy,
    Recipe,
    RecipeIngredient,
    RecipeMetadata,
    RecipeNutrition,
    ScaleRules,
    SourceRef,
    StoreContext,
    StoreProduct,
)
from app.services.prices.service import PricesService
from app.services.profile.service import ProfileService
from app.services.recipes.seed_tools import seed as seed_tools
from app.services.recipes.service import CatalogService

log = get_logger("seed_demo")
TZ = ZoneInfo("Europe/Moscow")
NOW = datetime.now(TZ)

# (name, unit, department, pack_qty, price_kopecks, kcal/100g)
INGREDIENTS = [
    ("Овсянка", "g", "бакалея", "900", 9999, "360"),
    ("Молоко", "ml", "молочка", "900", 8999, "60"),
    ("Яйца", "pcs", "молочка", "10", 11999, "155"),
    ("Мука", "g", "бакалея", "1000", 7999, "330"),
    ("Куриное филе", "g", "мясо-рыба", "1000", 32999, "110"),
    ("Гречка", "g", "бакалея", "900", 8999, "330"),
    ("Картофель", "g", "овощи-фрукты", "1000", 4999, "77"),
    ("Морковь", "g", "овощи-фрукты", "500", 2999, "35"),
    ("Лук репчатый", "g", "овощи-фрукты", "500", 2499, "40"),
    ("Сыр полутвёрдый", "g", "молочка", "500", 34999, "350"),
    ("Творог 5%", "g", "молочка", "500", 19999, "120"),
    ("Хлеб пшеничный", "g", "хлеб-выпечка", "400", 6999, "250"),
    ("Масло растительное", "ml", "бакалея", "500", 11999, "900"),
    ("Соль", "g", "бакалея", "500", 3999, "0"),
    ("Говядина", "g", "мясо-рыба", "1000", 39999, "187"),
    ("Свёкла", "g", "овощи-фрукты", "500", 3499, "42"),
    ("Капуста", "g", "овощи-фрукты", "1000", 3999, "27"),
    ("Рис", "g", "бакалея", "900", 10999, "330"),
    ("Рыба минтай", "g", "мясо-рыба", "1000", 24999, "72"),
    ("Сметана 15%", "g", "молочка", "300", 9999, "160"),
]
WATER = ("Вода водопроводная", "ml", "прочее")

# (title, primary_meal, kcal_per_100g, portion_weight_g, total_min, tools, ings)
# ings: (ingredient_name, qty в unit ингредиента)
RECIPES = [
    # завтраки
    ("Каша овсяная на молоке", "zavtrak", "102", "300", 25, ["stove", "pot"],
     [("Овсянка", "200"), ("Молоко", "400"), ("Соль", "5"), ("Вода водопроводная", "200")]),
    ("Омлет с сыром", "zavtrak", "154", "200", 20, ["stove", "pan"],
     [("Яйца", "4"), ("Сыр полутвёрдый", "60"), ("Молоко", "100"), ("Масло растительное", "10")]),
    ("Сырники со сметаной", "zavtrak", "180", "250", 35, ["stove", "pan"],
     [("Творог 5%", "400"), ("Мука", "100"), ("Яйца", "2"), ("Сметана 15%", "80")]),
    ("Блины пшеничные", "zavtrak", "160", "250", 40, ["stove", "pan"],
     [("Мука", "300"), ("Молоко", "400"), ("Яйца", "2"), ("Масло растительное", "20")]),
    ("Яичница с овощами", "zavtrak", "120", "250", 20, ["stove", "pan"],
     [("Яйца", "4"), ("Морковь", "100"), ("Лук репчатый", "80"), ("Масло растительное", "15")]),
    ("Творожная запеканка", "zavtrak", "140", "250", 50, ["oven", "baking_dish"],
     [("Творог 5%", "500"), ("Яйца", "2"), ("Мука", "60"), ("Сметана 15%", "60")]),
    # обеды
    ("Борщ со сметаной", "obed", "55", "400", 60, ["stove", "pot"],
     [("Говядина", "300"), ("Свёкла", "200"), ("Капуста", "200"), ("Картофель", "200"),
      ("Сметана 15%", "60")]),
    ("Суп куриный с рисом", "obed", "60", "400", 50, ["stove", "pot"],
     [("Куриное филе", "250"), ("Рис", "100"), ("Морковь", "100"), ("Лук репчатый", "80")]),
    ("Гречка с курицей", "obed", "130", "350", 40, ["stove", "pot", "pan"],
     [("Куриное филе", "300"), ("Гречка", "200"), ("Лук репчатый", "80"),
      ("Масло растительное", "20")]),
    ("Пюре с рыбой на пару", "obed", "95", "350", 45, ["stove", "pot"],
     [("Картофель", "500"), ("Рыба минтай", "300"), ("Молоко", "100"),
      ("Масло растительное", "10")]),
    ("Плов с курицей", "obed", "150", "350", 60, ["stove", "pot"],
     [("Куриное филе", "300"), ("Рис", "250"), ("Морковь", "150"), ("Лук репчатый", "100"),
      ("Масло растительное", "30")]),
    ("Суп овощной с фрикадельками", "obed", "70", "400", 55, ["stove", "pot"],
     [("Говядина", "250"), ("Картофель", "250"), ("Морковь", "100"), ("Капуста", "150")]),
    # ужины
    ("Курица запечённая с картофелем", "uzhin", "135", "350", 70, ["oven", "baking_dish"],
     [("Куриное филе", "400"), ("Картофель", "400"), ("Масло растительное", "25"),
      ("Лук репчатый", "100")]),
    ("Рыба тушёная с овощами", "uzhin", "90", "350", 45, ["stove", "pan"],
     [("Рыба минтай", "400"), ("Морковь", "150"), ("Лук репчатый", "100"),
      ("Масло растительное", "20")]),
    ("Гречка с говядиной", "uzhin", "140", "350", 50, ["stove", "pot"],
     [("Говядина", "300"), ("Гречка", "200"), ("Лук репчатый", "80"),
      ("Масло растительное", "20")]),
    ("Запеканка творожная сырная", "uzhin", "160", "300", 55, ["oven", "baking_dish"],
     [("Творог 5%", "400"), ("Сыр полутвёрдый", "100"), ("Яйца", "2"), ("Мука", "50")]),
    ("Котлеты куриные с рисом", "uzhin", "125", "350", 50, ["stove", "pan", "pot"],
     [("Куриное филе", "350"), ("Рис", "150"), ("Яйца", "1"), ("Лук репчатый", "80")]),
    ("Овощное рагу с говядиной", "uzhin", "85", "400", 60, ["stove", "pot"],
     [("Говядина", "250"), ("Картофель", "300"), ("Морковь", "150"), ("Капуста", "200")]),
]


def main() -> None:
    settings = load_settings()
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument(
        "--database", type=Path, help="Отдельная база демо; существующие записи не удаляются",
    )
    args = options.parse_args()
    if args.database:
        settings = Settings(values={**settings.values, "db_path": str(args.database.resolve())})
    ensure_dirs(settings)
    setup_native_libs(settings)
    setup_logging(settings)
    initialize_database(settings)
    factory = make_session_factory(make_engine(settings.path("db_path")))

    with session_scope(factory) as s:
        seed_tools(s)
        catalog = CatalogService(s)
        prices = PricesService(s)

        # ингредиенты + магазин + цены
        ing_ids: dict[str, int] = {}
        existing_ingredients = {item.name: item for item in catalog.list_ingredients()}
        existing_recipes = {item.source.source_id: item for item in catalog.list_recipes()}
        for name, unit, dep, _pack, _price, kcal in INGREDIENTS:
            ing = existing_ingredients.get(name) or catalog.add_ingredient(Ingredient(
                id=0, name=name, unit=unit, department=dep,
                nutrition_per_100g=Nutrients(
                    kcal=Decimal(kcal), protein_g=Decimal("5"),
                    fat_g=Decimal("3"), carbs_g=Decimal("10")),
                source_notes="synthetic demo",
            ))
            ing_ids[name] = ing.id
        water = existing_ingredients.get(WATER[0]) or catalog.add_ingredient(Ingredient(
            id=0, name=WATER[0], unit=WATER[1], department=WATER[2],
            purchase_policy=PurchasePolicy(kind="not_purchased",
                                           reason="вода из крана"),
            source_notes="synthetic demo",
        ))
        ing_ids[WATER[0]] = water.id

        store = prices.save_store(StoreContext(
            id=0, chain="lenta", external_store_id="demo-1",
            address="Демонстрационный адрес", channel="lo",
            resolution_source="manual", resolved_at=NOW,
        ))

        for name, unit, _dep, pack, price, _kcal in INGREDIENTS:
            ing_id = ing_ids[name]
            sku = f"demo-{ing_id}"
            product = StoreProduct(
                sku=sku, name=f"{name} {pack}{unit}", unit=unit, sale_kind="pack",
                pack_qty=Decimal(pack),
            )
            prices.add_observation(PriceObservation(
                store_id=store.id, sku=sku, observed_at=NOW, source="manual",
                price_kopecks=price, price_kind="manual", loyalty_applicable=False,
                product_snapshot=product,
                idempotency_key=f"demo-{store.id}-{sku}-{NOW.date()}",
            ))
            prices.propose_mapping(ing_id, store.id, sku, review_json='{"demo": true}')
            prices.confirm_mapping(ing_id, store.id, sku)

        # рецепты
        for idx, (title, meal, _kcal100, pw, tmin, tools, ings) in enumerate(RECIPES, 1):
            if f"demo-{idx}" in existing_recipes:
                continue
            kcal = Decimal("600") if meal == "obed" else Decimal("450")
            per_portion = Nutrients(kcal=kcal, protein_g=Decimal("20"),
                                    fat_g=Decimal("10"), carbs_g=Decimal("40"))
            per100 = per_portion.scaled(Decimal(100) / Decimal(pw))
            recipe = Recipe(
                id=0, revision=1, status="needs_review", title_ru=f"Демо: {title}",
                source=SourceRef(name="manual", source_id=f"demo-{idx}"),
                ingredients=[
                    RecipeIngredient(
                        ingredient_id=ing_ids[n], quantity=Decimal(q),
                        unit=next(i[1] for i in INGREDIENTS if i[0] == n)
                        if n != WATER[0] else WATER[1],
                    )
                    for n, q in ings
                ],
                tool_ids=tools,
                steps=[],
                issues=["Демонстрационный образец без инструкции; не использовать для готовки."],
                base_servings=Decimal("4"),
                portion_weight_g=Decimal(pw),
                nutrition=RecipeNutrition(per_100g=per100, per_portion=per_portion,
                                          precision="estimated",
                                          source_notes="synthetic demo"),
                metadata=RecipeMetadata(primary_meal=meal, meal_types=[meal],
                                        total_min=tmin, active_min=max(10, tmin // 2)),
                portion_rules=PortionRules(min=Decimal("0.5"), max=Decimal("2"),
                                           step=Decimal("0.25")),
                scale_rules=ScaleRules(scalable=True, min=Decimal("0.5"),
                                       max=Decimal("3")),
            )
            catalog.add_recipe(recipe)

        # профиль семьи
        profile_svc = ProfileService(s)
        if profile_svc.get_profile() is None:
            profile_svc.save_profile(FamilyProfile(
                members=[Member(id="m1", label="Аня", kcal_target=Decimal("1800")),
                         Member(id="m2", label="Борис", kcal_target=Decimal("2400"))],
                restrictions_answered=True,
                tools_answered=True,
                available_tool_ids=["stove", "pot", "pan", "knife", "board", "oven",
                                    "baking_dish"],
                location_query=LocationQuery(address="Демонстрационный адрес"),
                store_id=store.id,
                loyalty_card_enabled=True,
            ), expected_version=None)

    stats_note = "Демонстрационные образцы загружены без инструкций; в подборе меню не используются."
    log.info(stats_note)
    print(stats_note)


if __name__ == "__main__":
    main()
