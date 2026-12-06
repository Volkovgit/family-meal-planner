# Проба MCP «Ленты» — 2026-12-02

Endpoint: POST https://mcp.lenta.com/mcp (JSON-RPC 2.0, streamable HTTP,
заголовок Accept: application/json, text/event-stream).
initialize: HTTP 200, serverInfo «Lenta MCP Server 0.0.1», protocol 2025-03-26.
Кириллица в аргументах — только UTF-8 телом запроса (консольная кодировка
Windows ломает адрес; в адаптере — httpx с json=, проблемы нет).

## Инструменты (tools/list)

| Инструмент | Аргументы | Назначение |
|---|---|---|
| storefront_resolve_store | address? latitude? longitude? | Ближайшие хабы по форматам |
| storefront_products_search | query*, address/storeId, channel, page | Поиск товаров |
| storefront_product_details | id*, address/storeId, channel | Карточка товара |
| storefront_categories | address/storeId, channel, parentId | Дерево категорий |
| storefront_stores_list | city, query, page | Список магазинов |
| storefront_cart_link_create | items* [{id, quantity}] | Ссылка на корзину |
| storefront_user_profile | — | Профиль (токен Bearer, НЕ используем) |

## resolve_store (Москва, Тверская 1)

Возвращает hubs[]: id, aliasId, name, address, shopType, format, distance (метры).
Форматы: hyper, super, mm, dy, alco, zoo. Один хаб на формат; порядок ответа —
НЕ расстояние (distance дан явно, сортировать по нему). Для меню подходят
hyper/super/mm/dy; alco и zoo исключаются. Для следующих вызовов используется
aliasId как storeId. Каналы: lo (доставка), locc (самовывоз).

## Поиск и карточка товара

items[]: id, name, price, priceRegular, priceType («promo» в пробе),
discountPercent, stock, package («950мл»), slug, url, image; в details ещё
brand, ean, category, nutrition (текст).

## Цена по карте лояльности — НЕ ПОДТВЕРЖДЕНА

Отдельного поля цены по карте лояльности в ответах нет. Есть price/priceRegular
и priceType (возможные значения кроме «promo» протоколом не документированы).
Вывод по 05 §2: наблюдение priceType=promo сохраняется с исходными conditions и
applicability_confirmed=false. Это не подтверждённая цена для покупки с картой;
quote не включает её в известную сумму, не подменяет regular и не имитирует скидку.
Для того же магазина/SKU можно явно ввести ручную цену по карте с фасовкой.
Автоматические цены по карте остаются НЕЗАВЕРШЁННОЙ проверкой; номер карты не запрашивается.

## Фасовка и развес

package — текст («950мл»); структурированных min/step для развеса нет.
Парсинг фасовки из package; неизвестный размер/шаг → unknown, ручное уточнение.

Артефакты: data/source-checks/artifacts/lenta_*.json.
