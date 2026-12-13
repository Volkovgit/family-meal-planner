"use strict";
function updateMode(mode) {
  document.documentElement.dataset.mode = mode;
  document.querySelectorAll("[data-mode-choice]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.modeChoice === mode));
  });
}

function groupInputs(button) {
  const ids = new Set(button.dataset.ingredientIds.split(","));
  return Array.from(button.form.querySelectorAll(`input[name="${button.dataset.targetName}"]`))
    .filter((input) => ids.has(input.value));
}

function updateGroups(form) {
  const announcements = [];
  form.querySelectorAll("[data-ingredient-group]").forEach((button) => {
    const inputs = groupInputs(button);
    const count = inputs.filter((input) => input.checked).length;
    button.setAttribute("aria-pressed", count === 0 ? "false" : count === inputs.length ? "true" : "mixed");
    button.querySelector("[data-group-state]").textContent = `${count ? "Выбрано" : "Не выбрано"}: ${count}/${inputs.length}`;
    if (count) announcements.push(`${button.textContent.replace(/:.*$/, "").trim()}: ${count}/${inputs.length}`);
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

function assignMemberId(row) {
  const id = row.querySelector('[name="member_id"]');
  const label = row.querySelector('[name="member_label"]');
  const kcal = row.querySelector('[name="member_kcal"]');
  if (!label.value.trim() && !kcal.value.trim()) {
    id.value = "";
  } else if (!id.value) {
    id.value = `member_${crypto.randomUUID()}`;
  }
  const started = Boolean(label.value.trim() || kcal.value.trim());
  // E2E-27: разметка уже помечает первую строку required; JS держит это правило
  // для добавленных строк, не расходясь с серверной проверкой.
  label.required = started;
  kcal.required = started;
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.modeChoice) {
    const mode = button.dataset.modeChoice;
    document.cookie = `mp_mode=${mode}; Path=/; Max-Age=31536000; SameSite=Lax`;
    updateMode(mode);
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
    const rows = document.getElementById("members");
    const row = rows.querySelector(".member-row").cloneNode(true);
    row.querySelectorAll("input").forEach((input) => { input.value = ""; });
    assignMemberId(row);
    row.querySelector("[data-remove-member]").setAttribute("aria-label", "Удалить участника");
    rows.appendChild(row);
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
    if (row.parentElement.children.length > 1) row.remove();
    else {
      row.querySelectorAll("input").forEach((input) => { input.value = ""; });
      assignMemberId(row);
    }
  }
});

document.addEventListener("input", (event) => {
  const input = event.target;
  const row = input.closest(".member-row");
  if (row) assignMemberId(row);
  if (input.form && ["allergen_exclusions", "diet"].includes(input.name)) markRestrictions(input.form);
});

document.addEventListener("change", (event) => {
  const input = event.target;
  const form = input.form;
  if (!form) return;
  if (input.matches("[data-meal-select]")) applyMealFilter(form);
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

document.addEventListener("submit", (event) => {
  event.target.querySelectorAll(".member-row").forEach(assignMemberId);
});

function applyMealFilter(form) {
  const mealSelect = form.querySelector("[data-meal-select]");
  const recipeSelect = form.querySelector("[data-recipe-select]");
  if (!mealSelect || !recipeSelect) return;
  const meal = mealSelect.value;
  const indexField = form.querySelector("[data-meal-index-field]");
  const indexSelect = form.querySelector("[data-meal-index]");
  if (indexField && indexSelect) {
    const snack = meal === "perekus";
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

document.addEventListener("invalid", (event) => {
  const input = event.target;
  let details = input.closest("details");
  while (details) {
    details.open = true;
    details = details.parentElement.closest("details");
  }
  if (document.documentElement.dataset.mode === "user" && input.closest(".admin-only")) {
    updateMode("admin");
  }
}, true);

window.addEventListener("pageshow", () => {
  document.querySelectorAll("form").forEach(updateGroups);
  document.querySelectorAll("[data-replace-form]").forEach(applyMealFilter);
});
document.querySelectorAll('nav a:not(.is-empty)').forEach((link) => {
  if (link.pathname === location.pathname) link.setAttribute("aria-current", "page");
});
const adminNav = document.querySelector("details.admin-nav");
if (adminNav) {
  const adminNavQuery = window.matchMedia("(max-width: 600px)");
  const syncAdminNav = () => { adminNav.open = !adminNavQuery.matches; };
  syncAdminNav();
  adminNavQuery.addEventListener("change", syncAdminNav);
}
