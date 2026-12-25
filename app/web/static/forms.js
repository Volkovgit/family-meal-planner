"use strict";
// Признак работающего JS: на него опираются прогрессивные улучшения в styles.css
// (например, скрытие кнопок «Сохранить» в списке покупок при автосохранении).
document.documentElement.classList.add("has-js");

function groupInputs(button) {
  const ids = new Set(button.dataset.ingredientIds.split(","));
  return Array.from(button.form.querySelectorAll(`input[name="${button.dataset.targetName}"]`))
    .filter((input) => ids.has(input.value));
}

function pluralRu(value, one, few, many) {
  const mod100 = Math.abs(value) % 100;
  const mod10 = Math.abs(value) % 10;
  if (mod100 >= 11 && mod100 <= 14) return many;
  if (mod10 === 1) return one;
  if (mod10 >= 2 && mod10 <= 4) return few;
  return many;
}

function updateGroups(form) {
  const announcements = [];
  form.querySelectorAll("[data-ingredient-group]").forEach((button) => {
    const inputs = groupInputs(button);
    const count = inputs.filter((input) => input.checked).length;
    const state = `${count ? "Выбрано" : "Не выбрано"}: ${count}/${inputs.length}`;
    button.setAttribute("aria-pressed", count === 0 ? "false" : count === inputs.length ? "true" : "mixed");
    button.querySelector("[data-group-state]").textContent = state;
    // P1-04: доступное имя кнопки-категории сохраняет количество продуктов
    // («Выбрать все продукты категории: … — Выбрано 2 из 6 продуктов»).
    const label = button.dataset.groupLabel;
    if (label) {
      const word = pluralRu(inputs.length, "продукт", "продукта", "продуктов");
      button.setAttribute("aria-label", `Выбрать все продукты категории: ${label} — ${state.split(":")[0]} ${count} из ${inputs.length} ${word}`);
    }
    if (count) announcements.push(`${label || button.textContent.replace(/:.*$/, "").trim()}: ${count}/${inputs.length}`);
  });
  const sink = form.querySelector("[data-group-status-sink]");
  if (sink) sink.textContent = announcements.length ? `Выбрано — ${announcements.join("; ")}` : "Ничего не выбрано";
  form.querySelectorAll("[data-preset]").forEach((button) => {
    const ids = new Set(button.dataset.preset.split(","));
    const inputs = Array.from(form.querySelectorAll('[name="available_tool_ids"]'));
    const selected = inputs.filter((input) => input.checked);
    button.setAttribute("aria-pressed", String(selected.length > 0 && selected.length === ids.size && selected.every((input) => ids.has(input.value))));
  });
}

function markRestrictions(form) {
  const checked = form.querySelector('[name="excluded_ingredient_ids"]:checked, [name="dislikes"]:checked');
  const hasText = ["allergen_exclusions", "diet"].some((name) => form.elements.namedItem(name)?.value.trim());
  // Простой старт не спрашивает про ограничения отдельным переключателем.
  const target = form.querySelector('[name="restrictions_answer"][value="specified"]');
  if (target && (checked || hasText)) target.checked = true;
}

// P1-05: выбор «Едим всё, ограничений нет» очищает старые аллергены, диету и
// отмеченные продукты, иначе сервер вернёт конфликт «заполнены ограничения».
// Без JS значения остаются в полях, а серверная ошибка объясняет, что не так.
function clearRestrictionsForNone(form) {
  ["allergen_exclusions", "diet"].forEach((name) => {
    const field = form.querySelector(`[name="${name}"]`);
    if (field) field.value = "";
  });
  form.querySelectorAll('[name="excluded_ingredient_ids"], [name="dislikes"]').forEach((input) => {
    input.checked = false;
  });
  updateGroups(form);
}

function syncSnackSettings(form) {
  const toggle = form.querySelector("[data-snack-toggle]");
  const fields = form.querySelector("[data-snack-settings]");
  if (!toggle || !fields) return;
  fields.hidden = !toggle.checked;
  fields.querySelectorAll("input, select").forEach((input) => {
    input.disabled = !toggle.checked;
  });
}

// Пресеты меню (P2-02): клик по чипу подставляет значения в поля формы /start
// без перезагрузки. Без JS кнопка работает как submit GET-формы `/start?preset=…`.
function applyMenuPreset(button) {
  const form = document.querySelector("[data-menu-form]");
  const values = JSON.parse(button.dataset.presetValues || "{}");
  if (form) {
    Object.entries(values).forEach(([name, value]) => {
      const fields = Array.from(form.querySelectorAll(`[name="${name}"]`));
      if (!fields.length) return;
      const first = fields[0];
      if (first.type === "radio") {
        fields.forEach((radio) => { radio.checked = radio.value === String(value); });
        return;
      }
      if (first.type === "checkbox") {
        first.checked = Boolean(value) && value !== "0";
        return;
      }
      first.value = value == null ? "" : String(value);
    });
  }
  document.querySelectorAll("[data-menu-preset]").forEach((chip) => {
    chip.setAttribute("aria-pressed", String(chip.dataset.menuPreset === button.dataset.menuPreset));
  });
  const hint = document.querySelector("[data-preset-hint]");
  if (hint) hint.textContent = button.title || "Поля формы заполнены пресетом.";
}

// P1-06: поиск по продукту в пикере. Фильтрует чекбоксы по названию и обновляет
// счётчик «Показано N из M». Без JS поле остаётся поиском браузера по странице.
function filterIngredients(input) {
  const form = input.form;
  if (!form) return;
  const field = input.dataset.ingredientFilter;
  const container = form.querySelector(`[data-ingredient-options="${field}"]`);
  if (!container) return;
  const needle = input.value.trim().toLowerCase().replace(/ё/g, "е");
  const options = Array.from(container.querySelectorAll("[data-ingredient-option]"));
  let shown = 0;
  options.forEach((option) => {
    const name = (option.dataset.search || option.textContent || "").toLowerCase().replace(/ё/g, "е");
    const match = !needle || name.includes(needle);
    option.hidden = !match;
    if (match) shown += 1;
  });
  const counter = form.querySelector(`[data-ingredient-count="${field}"]`);
  if (counter) {
    const total = Number(counter.dataset.total || options.length);
    counter.textContent = `Показано ${shown} из ${total}`;
  }
}

// id, которые JS сам сгенерировал для новой строки: только их можно очистить,
// если пользователь стёр введённые имя и ккал. Сохранённый id участника
// (из профиля/сервера) не очищаем — строка должна получить ошибки валидации.
const generatedMemberIds = new WeakSet();

function assignMemberId(row) {
  const id = row.querySelector('[name="member_id"]');
  const label = row.querySelector('[name="member_label"]');
  const kcal = row.querySelector('[name="member_kcal"]');
  // Класс `.member-row` используется и вне формы участников (например, строки
  // кладовой «Что уже есть дома» на /shopping) — без полей участника выходим,
  // иначе submit/input падает с TypeError Cannot read properties of null.
  if (!id || !label || !kcal) return;
  const blank = !label.value.trim() && !kcal.value.trim();
  if (blank) {
    if (generatedMemberIds.has(id)) {
      id.value = "";
      generatedMemberIds.delete(id);
    }
  } else if (!id.value) {
    id.value = `member_${crypto.randomUUID()}`;
    generatedMemberIds.add(id);
  }
  const started = Boolean(label.value.trim() || kcal.value.trim());
  // E2E-27: разметка уже помечает первую строку required; JS держит это правило
  // для добавленных строк, не расходясь с серверной проверкой.
  label.required = started;
  kcal.required = started;
  // P0-04: скрытое поле member_<n> = "id|label|kcal" сохраняет ввод строки
  // при ошибке на /start (member_id может быть пустым у нескольких участников).
  const hidden = row.querySelector('input[name^="member_"][type="hidden"]:not([name="member_id"])');
  if (hidden && hidden.name !== "member_id") {
    hidden.value = `${id.value}|${label.value}|${kcal.value}`;
  }
  updateRemoveMemberLabel(row);
  // Строка без скрытого поля (если разметка страницы старая) не должна ломать форму.
}

function updateRemoveMemberLabel(row) {
  const button = row.querySelector("[data-remove-member]");
  if (!button) return;
  const label = row.querySelector('[name="member_label"]');
  const name = label ? label.value.trim() : "";
  button.setAttribute("aria-label", name ? `Удалить участника ${name}` : "Удалить участника");
}

function reindexMemberRows(rows) {
  const memberRows = Array.from(rows.querySelectorAll(".member-row"));
  // Сначала освобождаем имена скрытых member_<n>, чтобы не было временных совпадений.
  memberRows.forEach((row) => {
    const hidden = row.querySelector('input[type="hidden"][name^="member_"]:not([name="member_id"])');
    if (hidden) hidden.name = "member_pending";
  });
  memberRows.forEach((row, index) => {
    const labelInput = row.querySelector('[name="member_label"]');
    const kcalInput = row.querySelector('[name="member_kcal"]');
    if (labelInput) {
      labelInput.id = `member-label-${index}`;
      const label = labelInput.closest("label");
      if (label) label.htmlFor = `member-label-${index}`;
    }
    if (kcalInput) {
      kcalInput.id = `member-kcal-${index}`;
      const label = kcalInput.closest("label");
      if (label) label.htmlFor = `member-kcal-${index}`;
    }
    const hidden = row.querySelector('input[type="hidden"][name="member_pending"]');
    if (hidden) hidden.name = `member_${index}`;
    updateRemoveMemberLabel(row);
  });
}

// P08: после удаления строки участника фокус не должен падать на <body>.
// Возвращаем его на «Имя» соседней строки (предыдущей, иначе следующей) или
// на её кнопку удаления; если строк не осталось — на кнопку добавления.
function focusAfterMemberRemoval(rows, removedIndex) {
  const remaining = Array.from(rows.querySelectorAll(".member-row"));
  const targetRow = removedIndex > 0 ? remaining[removedIndex - 1] : remaining[0];
  const labelInput = targetRow ? targetRow.querySelector('[name="member_label"]') : null;
  const removeButton = targetRow ? targetRow.querySelector("[data-remove-member]") : null;
  const target = labelInput || removeButton || document.getElementById("add-member");
  if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.menuPreset) {
    // С JS пресет применяется на месте; без JS кнопка отправит GET /start?preset=…
    event.preventDefault();
    applyMenuPreset(button);
  }
  if (button.hasAttribute("data-ingredient-group")) {
    const inputs = groupInputs(button);
    const checked = !inputs.every((input) => input.checked);
    inputs.forEach((input) => { input.checked = checked; });
    markRestrictions(button.form);
    // Группа меняет только визуальное состояние кнопки; чекбоксы внутри
    // <details> не порождают события change, поэтому пересчитываем сами.
    updateGroups(button.form);
  }
  if (button.dataset.preset !== undefined) {
    const ids = new Set(button.dataset.preset.split(","));
    const inputs = Array.from(button.form.querySelectorAll('[name="available_tool_ids"]'));
    inputs.forEach((input) => { input.checked = ids.has(input.value); });
    const anyChecked = inputs.some((input) => input.checked);
    button.form.querySelector(`[name="tools_answer"][value="${anyChecked ? "specified" : "none"}"]`).checked = true;
    updateGroups(button.form);
  }
  if (button.id === "add-member") {
    const rows = document.getElementById("members-list") || document.getElementById("members");
    const source = rows.querySelector(".member-row");
    if (!source) return;
    const row = source.cloneNode(true);
    row.querySelectorAll("input").forEach((input) => { input.value = ""; });
    // Свежая копия строки не должна тащить aria-invalid/aria-describedby прошлой ошибки.
    row.querySelectorAll("[aria-invalid], [aria-describedby]").forEach((input) => {
      if (input.name !== "member_id") {
        input.removeAttribute("aria-invalid");
        input.removeAttribute("aria-describedby");
      }
    });
    row.querySelectorAll(".field-error").forEach((node) => node.remove());
    rows.appendChild(row);
    reindexMemberRows(rows);
    assignMemberId(row);
    row.querySelector('[name="member_label"]').focus();
  }
  if (button.hasAttribute("data-add-ingredient")) {
    const rows = button.form.querySelector("[data-recipe-ingredients]");
    const row = rows.querySelector("[data-recipe-ingredient]").cloneNode(true);
    row.querySelectorAll("input").forEach((input) => { input.value = ""; });
    row.querySelectorAll("select").forEach((select) => { select.selectedIndex = 0; });
    rows.appendChild(row);
    row.querySelector("select").focus();
  }
  if (button.hasAttribute("data-remove-ingredient")) {
    const row = button.closest("[data-recipe-ingredient]");
    if (row.parentElement.children.length > 1) row.remove();
    else {
      row.querySelectorAll("input").forEach((input) => { input.value = ""; });
      row.querySelectorAll("select").forEach((select) => { select.selectedIndex = 0; });
    }
  }
  if (button.hasAttribute("data-remove-member")) {
    const row = button.closest(".member-row");
    const rows = row.parentElement;
    if (rows.children.length > 1) {
      const memberRows = Array.from(rows.querySelectorAll(".member-row"));
      const removedIndex = memberRows.indexOf(row);
      row.remove();
      reindexMemberRows(rows);
      focusAfterMemberRemoval(rows, removedIndex);
    } else {
      row.querySelectorAll("input").forEach((input) => {
        input.value = "";
        if (input.name !== "member_id") {
          input.removeAttribute("aria-invalid");
          input.removeAttribute("aria-describedby");
        }
      });
      assignMemberId(row);
    }
  }
});

document.addEventListener("input", (event) => {
  const input = event.target;
  if (input.matches && input.matches("[data-ingredient-filter]")) filterIngredients(input);
  const row = input.closest(".member-row");
  if (row) assignMemberId(row);
  if (input.form && ["allergen_exclusions", "diet"].includes(input.name)) markRestrictions(input.form);
});

document.addEventListener("change", (event) => {
  const input = event.target;
  const form = input.form;
  if (!form) return;
  if (input.name === "restrictions_answer" && input.value === "none") clearRestrictionsForNone(form);
  if (input.matches("[data-meal-select]")) applyMealFilter(form);
  if (input.matches("[data-snack-toggle]")) syncSnackSettings(form);
  if (["excluded_ingredient_ids", "dislikes"].includes(input.name)) {
    markRestrictions(form);
    updateGroups(form);
  }
  if (["menu_excluded_ingredient_ids", "desired_ingredient_ids", "excluded_ingredient_ids"].includes(input.name)) updateGroups(form);
  if (input.name === "available_tool_ids") {
    const anyChecked = Boolean(form.querySelector('[name="available_tool_ids"]:checked'));
    form.querySelector(`[name="tools_answer"][value="${anyChecked ? "specified" : "none"}"]`).checked = true;
    updateGroups(form);
  }
  if (input.name === "tools_answer" && input.value === "none") {
    form.querySelectorAll('[name="available_tool_ids"]').forEach((checkbox) => { checkbox.checked = false; });
    updateGroups(form);
  }
});

// Оверлей расчёта меню: показывается для форм с data-generating-form, если
// браузерная проверка полей прошла (у форм с novalidate, например /start,
// пустые обязательные поля уходят на сервер без оверлея). Кнопка получает
// aria-disabled вместо disabled, чтобы браузер отправил её name/value
// (action=generate на /survey), а повторную отправку блокирует generationForms.
const generationForms = new WeakSet();
let activeGenerationButton = null;

function resetGenerationOverlay() {
  const overlay = document.getElementById("generation-overlay");
  if (overlay) overlay.hidden = true;
  document.body.classList.remove("is-generating-menu");
  if (activeGenerationButton) {
    activeGenerationButton.removeAttribute("aria-disabled");
    activeGenerationButton.classList.remove("is-generating");
    activeGenerationButton = null;
  }
}

function showGenerationOverlay(form, button) {
  const overlay = document.getElementById("generation-overlay");
  if (!overlay) return;
  generationForms.add(form);
  activeGenerationButton = button;
  button.setAttribute("aria-disabled", "true");
  button.classList.add("is-generating");
  document.body.classList.add("is-generating-menu");
  overlay.hidden = false;
}

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (generationForms.has(form)) {
    event.preventDefault();
    return;
  }
  form.querySelectorAll(".member-row").forEach(assignMemberId);
  rememberNavigationFocus();
  if (!form.matches("[data-generating-form]") || event.defaultPrevented) return;
  if (typeof form.checkValidity === "function" && !form.checkValidity()) return;
  const button = event.submitter || form.querySelector("[data-generating-submit]");
  if (!button || !button.matches("[data-generating-submit]")) return;
  showGenerationOverlay(form, button);
});

function applyMealFilter(form) {
  const mealSelect = form.querySelector("[data-meal-select]");
  const recipeSelect = form.querySelector("[data-recipe-select]");
  if (!mealSelect || !recipeSelect) return;
  const meal = mealSelect.value.split(":")[0];
  const indexField = form.querySelector("[data-meal-index-field]");
  const indexSelect = form.querySelector("[data-meal-index]");
  if (indexField && indexSelect) {
    const snack = meal === "perekus" && !mealSelect.value.includes(":");
    indexField.hidden = !snack;
    indexSelect.disabled = !snack;
  }
  let firstEnabled = null;
  Array.from(recipeSelect.options).forEach((option) => {
    const meals = (option.dataset.meals || "").split(",").map((value) => value.trim());
    const allowed = meals.length === 0 || meals.includes(meal);
    option.disabled = !allowed;
    option.hidden = !allowed;
    if (allowed && !firstEnabled) firstEnabled = option;
  });
  const selected = recipeSelect.selectedOptions[0];
  if (selected && selected.disabled && firstEnabled) recipeSelect.value = firstEnabled.value;
  const hint = form.querySelector("[data-meal-hint]");
  if (hint) hint.hidden = Boolean(firstEnabled);
}

// P1-02: список покупок — отметка «куплено» отправляется сразу по change
// без кнопки «Сохранить» на каждой строке; без JS кнопка остаётся рабочей.
async function submitShoppingCheck(form) {
  const item = form.closest("[data-shopping-item]");
  const checkbox = form.querySelector('input[name="bought"]');
  if (!item || !checkbox) return;
  // Скрытое поле previous хранит состояние до переключения: после change чекбокс
  // уже новый, поэтому previous — это инверсия нового значения.
  const previous = form.querySelector('input[name="previous"]');
  if (previous) previous.value = checkbox.checked ? "0" : "1";
  const status = document.querySelector("[data-shopping-status]");
  item.classList.toggle("is-bought", checkbox.checked);
  const mark = item.querySelector(".bought-mark");
  if (checkbox.checked && !mark) {
    const name = item.querySelector(".shopping-name");
    if (name) {
      name.append(" ");
      // P1-04: эмодзи в отметке скрыт от скринридера, как и в серверной разметке.
      const span = document.createElement("span");
      span.className = "bought-mark";
      const icon = document.createElement("span");
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = "✅";
      span.append(icon, " куплено");
      name.append(span);
    }
  } else if (!checkbox.checked && mark) {
    mark.remove();
  }
  const toggle = form.querySelector(".shopping-toggle");
  if (toggle) toggle.textContent = checkbox.checked ? "✓ куплено" : "Отметить купленным";
  const counters = document.querySelectorAll("[data-shopping-item]");
  const bought = Array.from(counters).filter((node) => node.classList.contains("is-bought")).length;
  if (status) {
    const total = counters.length;
    status.textContent = `Куплено ${bought} из ${total}`;
    status.setAttribute("aria-live", "polite");
    const remaining = document.querySelector("[data-shopping-remaining]");
    if (remaining) {
      remaining.textContent = total - bought > 0 ? ` · осталось ${total - bought}` : "";
    }
  }
  if (typeof window.fetch !== "function") {
    form.submit();
    return;
  }
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: new URLSearchParams(new FormData(form)),
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Requested-With": "fetch",
      },
      credentials: "same-origin",
      redirect: "follow",
    });
    if (!response.ok) throw new Error(`shopping check failed: ${response.status}`);
  } catch (error) {
    // Сеть/сервер недоступны — обычная отправка формы (303 → /shopping).
    form.submit();
    return;
  }
  if (status) status.setAttribute("data-shopping-saved", "1");
}

document.addEventListener("change", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement)) return;
  if (input.name !== "bought" || !input.closest("[data-shopping-check]")) return;
  const form = input.form;
  if (!form) return;
  // Автосохранение по change; кнопка «Сохранить» остаётся для браузеров без JS.
  submitShoppingCheck(form);
});

document.addEventListener("invalid", (event) => {
  const input = event.target;
  let details = input.closest("details");
  while (details) {
    details.open = true;
    details = details.parentElement.closest("details");
  }
}, true);

// P1-04: после ответа сервера фокус переносится на сообщение об ошибке
// (сводка `#form-errors` или блок ошибки `[data-error-message]`), чтобы скринридер
// объявил, что пошло не так. Работает без JS: сообщения уже `role="alert"`.
function focusErrorTarget() {
  let target = document.querySelector("#form-errors, [data-error-message]");
  if (!target) target = document.querySelector('[aria-invalid="true"]');
  if (!target) {
    const fieldError = document.querySelector(".field-error");
    if (fieldError) {
      fieldError.setAttribute("tabindex", "-1");
      target = fieldError;
    }
  }
  if (!target || typeof target.focus !== "function") return;
  target.focus({ preventScroll: false });
}

// P1-04: после успешной отправки формы (POST → 303) фокус на новой странице
// не должен оставаться на BODY. Запоминаем отправку в sessionStorage и на
// следующей странице переводим фокус на <main> (tabindex="-1"), если нет ошибок
// и фокус не установлен полем/скриптом (тогда не перехватываем).
const NAV_FOCUS_KEY = "mp_focus_main_after_navigation";

function rememberNavigationFocus() {
  try {
    sessionStorage.setItem(NAV_FOCUS_KEY, "1");
  } catch (error) {
    // sessionStorage может быть недоступен — навигация без переноса фокуса.
  }
}

function focusMainAfterNavigation() {
  let pending = false;
  try {
    pending = sessionStorage.getItem(NAV_FOCUS_KEY) === "1";
    sessionStorage.removeItem(NAV_FOCUS_KEY);
  } catch (error) {
    return;
  }
  if (!pending) return;
  if (document.querySelector("#form-errors, [data-error-message], .field-error")) return;
  const active = document.activeElement;
  if (active && active !== document.body && active !== document.documentElement) return;
  const main = document.getElementById("main-content") || document.querySelector("main");
  if (main && typeof main.focus === "function") main.focus({ preventScroll: true });
}

// P07: после ошибки валидации POST /start в расширенном режиме URL остаётся
// /start, и F5 открывает простой режим. Если форма уже в advanced, а mode в
// query нет — дописываем ?mode=advanced (прочие параметры сохраняем);
// simple и URL, где mode уже есть, не трогаем.
function syncStartModeUrl() {
  const location = window.location;
  const history = window.history;
  if (!location || !history || typeof history.replaceState !== "function") return;
  const pathname = location.pathname || "";
  if (pathname !== "/start" && !pathname.endsWith("/start")) return;
  const modeInput = document.querySelector('form[data-menu-form] input[name="mode"]') ||
    document.querySelector('form[method="post"] input[name="mode"]');
  if (!modeInput || modeInput.value !== "advanced") return;
  const params = new URLSearchParams(location.search || "");
  if (params.has("mode")) return;
  params.set("mode", "advanced");
  history.replaceState(null, "", `${pathname}?${params.toString()}${location.hash || ""}`);
}

window.addEventListener("pageshow", () => {
  resetGenerationOverlay();
  document.querySelectorAll("form").forEach((form) => {
    updateGroups(form);
    syncSnackSettings(form);
  });
  document.querySelectorAll("[data-replace-form]").forEach(applyMealFilter);
  focusErrorTarget();
  focusMainAfterNavigation();
});
// P1-04: если после перезагрузки по ошибке фокус остался на BODY,
// переносим его на сообщение об ошибке (`#form-errors`/заголовок error.html).
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => {
    focusErrorTarget();
    focusMainAfterNavigation();
    syncStartModeUrl();
  });
} else {
  focusErrorTarget();
  focusMainAfterNavigation();
  syncStartModeUrl();
}
// P1-04: сервер уже помечает активный раздел `aria-current` (span внутри ссылки);
// JS дублирует маркер на самой ссылке для CSS `nav a[aria-current="page"]`.
// Только основная навигация шапки: иначе маркер получают все
// ссылки фильтров (`/feedback?meal=…`) и оглавления дней (`#day-…`) с тем же путём.
document.querySelectorAll('header nav a:not(.is-empty)').forEach((link) => {
  if (link.pathname === location.pathname && !link.querySelector('[aria-current="page"]')) {
    link.setAttribute("aria-current", "page");
  }
});
