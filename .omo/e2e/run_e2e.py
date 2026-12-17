"""E2E-прогон: бизнес-кейсы в реальном браузере (Chromium/Playwright).

Запуск: python .omo/e2e/run_e2e.py --base http://127.0.0.1:8011
Результаты: .omo/e2e/shots/*.png, .omo/e2e/findings.json.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parent
SHOTS = ROOT / "shots"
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
            note("мажор", case, "Ошибка в браузере / HTTP 5xx", err)
        self.errors.clear()


def expect(condition: bool, severity: str, case: str, summary: str, detail: str = "") -> bool:
    if not condition:
        note(severity, case, summary, detail)
    return bool(condition)


def text(page: Page) -> str:
    return page.locator("body").inner_text()


def submit_setup(page: Page) -> None:
    page.locator("form[action='/setup'] button:not([type='button'])").first.click()
    page.wait_for_load_state("networkidle")


def main(base: str) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="ru-RU")
        page = context.new_page()
        rec = Recorder(page)

        # ---- Кейс 1: первый запуск, пустая семья
        page.goto(base + "/", wait_until="networkidle")
        body = text(page)
        shot(page, "01_home_empty")
        expect("Настроить семью" in body, "минор", "home", "Нет приглашения настроить семью")
        expect("Ваши сохранённые периоды" in body, "инфо", "home", "Нет блока сохранённых периодов")
        page.get_by_role("link", name=re.compile("Настроить семью")).first.click()
        page.wait_for_load_state("networkidle")
        shot(page, "02_setup_empty")
        body = text(page)
        expect("Настройки семьи" in body, "мажор", "setup", "Страница настроек не открылась")

        # пустая отправка формы
        page.locator("form[action='/setup'] button:not([type='button'])").first.click()
        page.wait_for_timeout(1500)
        shot(page, "03_setup_empty_submit")
        body = text(page)
        if page.url.endswith("/setup"):
            note("высокий", "setup", "Пустая форма семьи не отклонена с пояснением",
                 body[:400].replace("\n", " | "))
        else:
            note("инфо", "setup", "Пустая форма отклонена", page.url)

        # корректное заполнение
        page.goto(base + "/setup", wait_until="networkidle")
        page.fill("input[name='member_label']", "Маша")
        page.fill("input[name='member_kcal']", "2000")
        page.locator("input[name='restrictions_answer'][value='none']").check()
        page.locator("input[name='tools_answer'][value='none']").check()
        page.locator("button[data-preset]").first.click()
        shot(page, "04_setup_filled")
        rec.flush("setup")
        submit_setup(page)
        shot(page, "05_home_after_setup")
        body = text(page)
        expect("Маша" in body, "мажор", "setup", "Семья не сохранилась / не видна на главной",
               body[:300].replace("\n", " | "))

        # переключатель режима
        page.locator("button[data-mode-choice='admin']").click()
        page.wait_for_timeout(500)
        shot(page, "06_admin_mode")
        expect(page.locator("html").get_attribute("data-mode") == "admin", "высокий", "mode",
               "Переключатель «Админ» не меняет data-mode")
        rec.flush("home")

        # ---- Кейс 2: анкета, 3 шага
        page.goto(base + "/", wait_until="networkidle")
        page.locator("form[action='/week'] button[type='submit']").first.click()
        page.wait_for_load_state("networkidle")
        shot(page, "07_survey_step1")
        body = text(page)
        expect("/survey" in page.url, "мажор", "survey", "Кнопка создания меню не ведёт в анкету", page.url)
        expect("Шаг 1 из 3" in body, "минор", "survey", "Нет индикатора шага 1")
        chips = page.locator("#menu_excluded_ingredient_ids input[type='checkbox']")
        if chips.count():
            chips.first.check()
        page.get_by_role("button", name="Далее: желательные продукты").click()
        page.wait_for_load_state("networkidle")
        shot(page, "08_survey_step2")
        page.get_by_role("button", name="Далее: период").click()
        page.wait_for_load_state("networkidle")
        shot(page, "09_survey_step3")
        body = text(page)
        expect("Период меню" in body, "мажор", "survey", "Шаг 3 не открылся")
        expect("Маша" in body, "высокий", "survey", "Семья не попала на шаг 3")
        expect("2000" in body, "высокий", "survey", "Калорийность семьи не попала на шаг 3")
        rec.flush("survey")

        # ---- Кейс 3: генерация меню
        page.get_by_role("button", name="Рассчитать меню").click()
        page.wait_for_load_state("networkidle", timeout=180_000)
        shot(page, "10_generate_result")
        body = text(page)
        print("URL после генерации:", page.url)
        print("Начало результата:\n", body[:1500])
        rec.flush("generate")

        # ---- Кейс 4: принятие меню, покупки, PDF
        accept = page.get_by_role("button", name=re.compile("Принять меню"))
        if accept.count():
            accept.first.click()
            page.wait_for_load_state("networkidle")
            shot(page, "11_plan")
            body = text(page)
            expect("Меню принято" in body, "мажор", "plan", "Меню не принято / нет статуса")
            expect("Заполнено" in body, "минор", "plan", "Нет прогресса заполнения")
            page.get_by_role("link", name=re.compile("Список покупок")).first.click()
            page.wait_for_load_state("networkidle")
            shot(page, "12_shopping")
            body = text(page)
            expect("Список покупок" in body, "мажор", "shopping", "Список покупок не открылся")
            boxes = page.locator("input[name='bought']")
            if boxes.count():
                boxes.first.check()
                page.locator("form.shopping-check button").first.click()
                page.wait_for_load_state("networkidle")
                shot(page, "13_shopping_checked")
                checked = page.locator("input[name='bought']:checked").count()
                expect(checked == 1, "высокий", "shopping", f"Отметка не сохранилась (checked={checked})")
            with page.expect_download(timeout=90_000) as dl:
                page.get_by_role("link", name=re.compile("Скачать список PDF")).first.click()
            download = dl.value
            pdf_path = ROOT / "shopping.pdf"
            download.save_as(str(pdf_path))
            expect(pdf_path.exists() and pdf_path.stat().st_size > 5000, "высокий", "pdf",
                   "PDF не скачался или слишком мал", str(pdf_path))
            print("PDF:", pdf_path, pdf_path.stat().st_size if pdf_path.exists() else "-")
            page.get_by_role("link", name=re.compile("Вернуться к меню")).first.click()
            page.wait_for_load_state("networkidle")
            details = page.locator("details summary")
            if details.count():
                details.first.click()
                page.wait_for_timeout(300)
                shot(page, "14_plan_recipe_open")
            rec.flush("shopping")
        else:
            note("мажор", "generate", "Нет кнопки принятия меню",
                 f"URL={page.url}, тело: {body[:800]}".replace("\n", " | "))

        # ---- Кейс 5: замена блюда
        page.goto(base + "/plan", wait_until="networkidle")
        shot(page, "15_plan_direct")
        if page.locator("form[action='/replace']").count():
            shot(page, "16_replace_form")
        else:
            note("средний", "replace", "На странице меню нет формы замены блюда", page.url)
        rec.flush("replace")

        # ---- Кейс 6: админ-разделы
        context.add_cookies([{"name": "mp_mode", "value": "admin", "url": base}])
        page.goto(base + "/catalog", wait_until="networkidle")
        shot(page, "17_catalog")
        body = text(page)
        expect("Рецепты и продукты" in body, "мажор", "catalog", "Каталог не открылся",
               body[:300].replace("\n", " | "))
        page.goto(base + "/candidates", wait_until="networkidle")
        shot(page, "18_candidates")
        body = text(page)
        expect("кандидат" in body.lower() or "рецепт" in body.lower(), "средний", "candidates",
               "Страница кандидатов пуста", body[:400].replace("\n", " | "))
        rec.flush("catalog")

        # ---- Кейс 7: ошибки и адреса
        page.goto(base + "/plan?week=2099-W01", wait_until="networkidle")
        shot(page, "19_plan_unknown_week")
        body = text(page)
        expect("не найден" in body or "Ошибка" in body or "Создать меню" in body, "минор", "errors",
               "Нет понятного сообщения для несуществующего периода", body[:300].replace("\n", " | "))
        page.goto(base + "/preview?id=999999", wait_until="networkidle")
        shot(page, "20_preview_missing")
        body = text(page)
        expect("не найден" in body or "Ошибка" in body, "минор", "errors",
               "Нет понятного сообщения для несуществующего черновика", body[:300].replace("\n", " | "))
        page.goto(base + "/nonexistent", wait_until="networkidle")
        shot(page, "21_404")
        rec.flush("errors")

        # ---- Кейс 8: мобильная ширина
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(base + "/plan", wait_until="networkidle")
        shot(page, "22_plan_mobile")
        overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 2")
        expect(not overflow, "средний", "responsive", "Горизонтальная прокрутка на телефоне")
        page.goto(base + "/setup", wait_until="networkidle")
        shot(page, "23_setup_mobile")
        page.goto(base + "/", wait_until="networkidle")
        shot(page, "24_home_mobile")
        page.set_viewport_size({"width": 1280, "height": 900})
        rec.flush("responsive")

        browser.close()

    (ROOT / "findings.json").write_text(
        json.dumps(FINDINGS, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nНайдено замечаний: {len(FINDINGS)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8011")
    main(parser.parse_args().base)
