"""E2E-прогон v2: сквозные бизнес-кейсы в реальном браузере (Chromium/Playwright).

Запуск: python .omo/e2e/run_e2e_v2.py --base http://127.0.0.1:8011
Результаты: .omo/e2e/shots2/*.png, .omo/e2e/findings2.json.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parent
SHOTS = ROOT / "shots2"
FINDINGS: list[dict[str, str]] = []


def note(severity: str, case: str, summary: str, detail: str = "") -> None:
    FINDINGS.append({"severity": severity, "case": case, "summary": summary, "detail": detail})
    print(f"[{severity}] {case}: {summary}")


def shot(page: Page, name: str) -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"{name}.png"), full_page=True)


class Recorder:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.errors: list[str] = []
        page.on("console", self._console)
        page.on("pageerror", lambda exc: self.errors.append(f"pageerror: {exc}"))
        page.on("response", self._response)

    def _console(self, msg: object) -> None:
        try:
            if msg.type == "error":  # type: ignore[attr-defined]
                self.errors.append(f"console: {msg.text}")  # type: ignore[attr-defined]
        except Exception:
            pass

    def _response(self, response: object) -> None:
        try:
            if response.status >= 500:  # type: ignore[attr-defined]
                self.errors.append(f"HTTP {response.status} {response.url}")  # type: ignore[attr-defined]
        except Exception:
            pass

    def flush(self, case: str) -> None:
        for err in self.errors:
            if "404" in err and ("Failed to load resource" in err):
                continue  # ожидаемые 404 на краевых адресах
            note("мажор", case, "Ошибка JS или HTTP 5xx", err)
        self.errors.clear()


def expect(condition: bool, severity: str, case: str, summary: str, detail: str = "") -> bool:
    if not condition:
        note(severity, case, summary, detail)
    return bool(condition)


def text(page: Page) -> str:
    return page.locator("body").inner_text()


def save_setup(page: Page, base: str, tools: str = "all") -> None:
    page.goto(base + "/setup", wait_until="networkidle")
    rows = page.locator(".member-row")
    while rows.count() > 1:
        page.locator("[data-remove-member]").last.click()
    page.fill("input[name='member_label']", "Маша")
    page.fill("input[name='member_kcal']", "2000")
    page.locator("input[name='restrictions_answer'][value='none']").check()
    page.locator("input[name='tools_answer'][value='specified']").check()
    boxes = page.locator("input[name='available_tool_ids']")
    for i in range(boxes.count()):
        box = boxes.nth(i)
        if tools == "all" or tools == "preset":
            box.check()
    shot(page, "01_setup_all_tools")
    page.locator("form[action='/setup'] button:not([type='button'])").first.click()
    page.wait_for_load_state("networkidle")


def main(base: str) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="ru-RU")
        page = context.new_page()
        rec = Recorder(page)

        # ---------- Кейс A: настройки семьи и пресеты инструментов ----------
        page.goto(base + "/setup", wait_until="networkidle")
        shot(page, "02_setup_tools_list")
        tool_names = page.locator("input[name='available_tool_ids']")
        print("Инструментов в справочнике:", tool_names.count())
        preset_label = page.locator("button[data-preset]").first.inner_text()
        print("Первый пресет:", preset_label)

        # пресет «Базовая кухня» — как поведёт себя расчёт? Проверим отдельно ниже.
        save_setup(page, base, "all")
        body = text(page)
        shot(page, "03_home_with_family")
        expect(page.url.rstrip("/") == base.rstrip("/"), "мажор", "setup",
               "После сохранения семьи нет возврата на главную", page.url)
        expect("Маша" in body, "мажор", "setup", "Участник не отображается на главной",
               body[:300].replace("\n", " | "))
        rec.flush("setup")

        # ---------- Кейс B: анкета, шаг 1–3, генерация 7 дней ----------
        page.goto(base + "/", wait_until="networkidle")
        page.locator("form[action='/week'] button[type='submit']").first.click()
        page.wait_for_load_state("networkidle")
        shot(page, "04_survey_step1")
        body = text(page)
        expect("Шаг 1 из 3" in body, "минор", "survey", "Нет индикатора шага 1")
        # групповая кнопка исключения
        group_buttons = page.locator("[data-ingredient-group]")
        print("Групп исключений:", group_buttons.count())
        if group_buttons.count():
            group_buttons.first.click()
            shot(page, "05_survey_group_selected")
            state = group_buttons.first.inner_text()
            print("Состояние группы после клика:", state.replace("\n", " "))
            expect("Выбрано" in state, "высокий", "survey",
                   "Кнопка группы не изменила состояние", state.replace("\n", " "))
            group_buttons.first.click()  # снять
        page.get_by_role("button", name="Далее: желательные продукты").click()
        page.wait_for_load_state("networkidle")
        shot(page, "06_survey_step2")
        body = text(page)
        expect("Шаг 2 из 3" in body, "минор", "survey", "Нет шага 2")
        page.get_by_role("button", name="Далее: период").click()
        page.wait_for_load_state("networkidle")
        shot(page, "07_survey_step3")
        body = text(page)
        expect("Шаг 3 из 3" in body, "минор", "survey", "Нет шага 3")
        expect("2000" in body, "высокий", "survey", "Калорийность семьи не показана")
        rec.flush("survey")

        # ---------- Кейс C: генерация 7 дней ----------
        page.get_by_role("button", name="Рассчитать меню").click()
        page.wait_for_load_state("networkidle", timeout=180_000)
        shot(page, "08_generate_7d")
        body = text(page)
        print("URL после генерации:", page.url)
        ok = "Меню проверено — можно принять" in body
        expect(ok, "мажор", "generate", "Генерация 7 дней не дала готового меню",
               body[:800].replace("\n", " | "))
        if not ok:
            print(body[:2500])

        # ---------- Кейс D: меню — содержимое, порции, калории ----------
        accept = page.get_by_role("button", name=re.compile("Принять меню"))
        if accept.count():
            # проверить прогресс и первые слоты
            filled = page.locator(".meal-slot").count()
            print("Слотов в сетке:", filled)
            expect(filled == 21, "высокий", "menu", f"Ожидалось 21 слот, найдено {filled}")
            first_title = page.locator(".meal-title").first.inner_text()
            print("Первое блюдо:", first_title)
            details = page.locator("details summary")
            if details.count():
                details.first.click()
                page.wait_for_timeout(300)
                shot(page, "09_menu_recipe_open")
                inner = text(page)
                expect("Ингредиенты" in inner or "Шаги" in inner, "средний", "menu",
                       "В раскрытом рецепте нет ингредиентов/шагов")
            accept.first.click()
            page.wait_for_load_state("networkidle")
            shot(page, "10_plan_accepted")
            body = text(page)
            expect("Меню принято" in body, "мажор", "plan", "Меню не принято",
                   body[:500].replace("\n", " | "))
            expect("₽" not in body, "инфо", "plan", "В меню без цен всё же показаны рубли")
            rec.flush("plan")

            # ---------- Кейс E: покупки ----------
            page.get_by_role("link", name=re.compile("Список покупок")).first.click()
            page.wait_for_load_state("networkidle")
            shot(page, "11_shopping")
            body = text(page)
            expect("Список покупок" in body, "мажор", "shopping", "Список покупок не открылся",
                   body[:400].replace("\n", " | "))
            items = page.locator(".shopping-item")
            print("Позиций в списке покупок:", items.count())
            expect(items.count() > 0, "высокий", "shopping", "Список покупок пуст")
            checkboxes = page.locator("input[name='bought']")
            if checkboxes.count() >= 2:
                checkboxes.nth(0).check()
                page.locator("form.shopping-check button").nth(0).click()
                page.wait_for_load_state("networkidle")
                checkboxes.nth(1).check()
                page.locator("form.shopping-check button").nth(1).click()
                page.wait_for_load_state("networkidle")
                shot(page, "12_shopping_two_checked")
                checked = page.locator("input[name='bought']:checked").count()
                expect(checked == 2, "высокий", "shopping",
                       f"Отметки покупок не сохраняются (checked={checked})")
            # устаревшая галочка: повторная отправка с previous=0 при уже True
            stale = page.evaluate("""() => {
              const form = document.querySelector('form.shopping-check');
              const data = new FormData(form);
              data.set('previous', '0');
              return fetch('/shopping/check', {method: 'POST', body: data, redirect: 'manual'})
                .then(r => r.status);
            }""")
            print("Ответ на устаревшую галочку:", stale)
            expect(stale == 409, "инфо", "shopping", "Устаревшая галочка не даёт 409", str(stale))
            # PDF
            try:
                with page.expect_download(timeout=90_000) as dl:
                    page.get_by_role("link", name=re.compile("Скачать список PDF")).first.click()
                dl.value.save_as(str(ROOT / "shopping.pdf"))
                size = (ROOT / "shopping.pdf").stat().st_size
                print("PDF размер:", size)
                expect(size > 5000, "высокий", "pdf", "PDF слишком маленький", str(size))
            except Exception as exc:  # noqa: BLE001
                note("мажор", "pdf", "PDF не скачался", repr(exc))
            rec.flush("shopping")

            # ---------- Кейс F: замена блюда ----------
            page.goto(base + "/plan", wait_until="networkidle")
            replace_forms = page.locator("form[action='/replace']")
            print("Форм замены:", replace_forms.count())
            expect(replace_forms.count() > 0, "высокий", "replace",
                   "Нет формы замены блюда на странице меню", page.url)
            if replace_forms.count():
                form = replace_forms.first
                selects = form.locator("select")
                print("Select в форме замены:", [selects.nth(i).get_attribute("name") for i in range(selects.count())])
                options = form.locator("select[name='recipe_id'] option")
                print("Вариантов замены:", options.count())
                if options.count() > 1:
                    form.locator("select[name='recipe_id']").select_option(index=1)
                    shot(page, "13_replace_form_filled")
                    form.locator("button").first.click()
                    page.wait_for_load_state("networkidle")
                    shot(page, "14_replace_preview")
                    body = text(page)
                    expect("Меню проверено" in body or "принять" in body.lower(), "высокий",
                           "replace", "Замена блюда не дала валидный предпросмотр",
                           body[:600].replace("\n", " | "))
                    rec.flush("replace")

            # ---------- Кейс G: возврат к принятому меню после черновика ----------
            page.goto(base + "/", wait_until="networkidle")
            shot(page, "15_home_after_all")
            body = text(page)
            expect("Меню готово и принято" in body, "высокий", "home",
                   "На главной нет блока принятого меню")
            # история
            expect("Ваши сохранённые периоды" in body, "инфо", "home", "Нет истории периодов")
            rec.flush("home")
        else:
            note("мажор", "generate", "Нет кнопки «Принять меню»", page.url)

        # ---------- Кейс H: 31 день ----------
        page.goto(base + "/survey?week=2026-W49&step=3", wait_until="networkidle")
        body = text(page)
        if "Период меню" in body:
            page.fill("input[name='start_date']", "2027-01-15")
            page.select_option("select[name='duration_days']", "31")
            shot(page, "16_survey_31d")
            page.get_by_role("button", name="Рассчитать меню").click()
            page.wait_for_load_state("networkidle", timeout=180_000)
            shot(page, "17_generate_31d")
            body = text(page)
            print("URL 31 день:", page.url)
            slots = page.locator(".meal-slot").count()
            print("Слотов после 31 дня:", slots)
            if "Меню проверено" in body:
                print("31 день: меню собрано")
            else:
                note("высокий", "generate31", "Меню на 31 день не собрано",
                     body[:800].replace("\n", " | "))
            rec.flush("generate31")
        else:
            note("средний", "generate31", "Не удалось открыть шаг 3 анкеты", page.url)

        # ---------- Кейс I: краевые адреса и ошибки ----------
        page.goto(base + "/survey?week=2026-W49&step=99", wait_until="networkidle")
        shot(page, "18_survey_bad_step")
        body = text(page)
        expect("Неизвестный шаг" in body, "инфо", "errors",
               "Нет сообщения о неизвестном шаге", body[:300].replace("\n", " | "))
        page.goto(base + "/preview?id=999999", wait_until="networkidle")
        shot(page, "19_preview_missing")
        body = text(page)
        expect("не найден" in body, "инфо", "errors", "Нет 404 для несуществующего черновика",
               body[:300].replace("\n", " | "))
        page.goto(base + "/", wait_until="networkidle")
        page.goto(base + "/", wait_until="networkidle")
        rec.flush("errors")

        # ---------- Кейс J: мобильная ширина ----------
        page.set_viewport_size({"width": 390, "height": 844})
        for path, name in [("/", "home"), ("/plan", "plan"), ("/shopping", "shopping"),
                           ("/setup", "setup")]:
            page.goto(base + path, wait_until="networkidle")
            shot(page, f"20_mobile_{name}")
            overflow = page.evaluate(
                "document.documentElement.scrollWidth > window.innerWidth + 2")
            expect(not overflow, "средний", "responsive",
                   f"Горизонтальная прокрутка на телефоне: {path}")
        page.set_viewport_size({"width": 1280, "height": 900})
        rec.flush("responsive")

        browser.close()

    (ROOT / "findings2.json").write_text(
        json.dumps(FINDINGS, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nНайдено замечаний: {len(FINDINGS)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8011")
    main(parser.parse_args().base)
