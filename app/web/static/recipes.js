"use strict";

// P11: disabled у сфокусированной кнопки сбрасывает фокус на body; после ответа
// возвращаем фокус на нажатую кнопку, если пользователь не увёл его из карточки.
function restoreVoteFocus(button, card) {
  if (!button || button.disabled || !card.contains(button)) return;
  const active = document.activeElement;
  if (
    !active ||
    active === document.body ||
    active === document.documentElement ||
    card.contains(active)
  ) {
    button.focus({ preventScroll: true });
  }
}

// P09: «избранное: N» — общее число лайков на всех страницах, поэтому меняем
// счётчик на дельту состояния этой карточки (было like / стало like).
function updateLikedCounter(wasLiked, verdict) {
  const likedNow = verdict === "like";
  if (likedNow === wasLiked) return;
  const label = document.querySelector('label[for="recipes-liked"]');
  if (!label) return;
  const text = label.textContent || "";
  const match = /избранное: (\d+)/.exec(text);
  if (!match) return;
  const next = Math.max(0, Number(match[1]) + (likedNow ? 1 : -1));
  label.textContent = text.replace(/избранное: \d+/, `избранное: ${next}`);
}

document.addEventListener("submit", async (event) => {
  const form = event.target.closest("[data-recipe-vote]");
  if (!form) return;
  const card = form.closest(".recipe-card");
  if (!card) return;
  if (typeof window.fetch !== "function") return;
  event.preventDefault();
  if (card.dataset.voting === "1") return;
  const verdict = form.querySelector('input[name="verdict"]')?.value;
  if (!verdict) return;
  const buttons = Array.from(card.querySelectorAll("[data-recipe-vote] button"));
  const wasLiked = buttons.some(
    (button) => button.dataset.verdict === "like" && button.getAttribute("aria-pressed") === "true"
  );
  const active = document.activeElement;
  const submitter = event.submitter;
  const focusTarget =
    (submitter && card.contains(submitter) ? submitter : null) ||
    (active && card.contains(active) ? active : null) ||
    form.querySelector("button");
  card.dataset.voting = "1";
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: new URLSearchParams(new FormData(form)),
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Requested-With": "fetch",
      },
      credentials: "same-origin",
    });
    if (!response.ok) throw new Error(`vote failed: ${response.status}`);
    buttons.forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.verdict === verdict));
    });
    updateLikedCounter(wasLiked, verdict);
  } catch (error) {
    delete card.dataset.voting;
    buttons.forEach((button) => { button.disabled = false; });
    form.submit();
    return;
  }
  delete card.dataset.voting;
  buttons.forEach((button) => { button.disabled = false; });
  restoreVoteFocus(focusTarget, card);
});

function normalizeFilterText(value) {
  return String(value || "").toLowerCase().replace(/ё/g, "е").trim();
}

function initRecipeMultiselect(details) {
  const summary = details.querySelector("summary");
  const summaryValue = details.querySelector("[data-multiselect-summary]");
  if (!summary || !summaryValue) return;
  const searchWrap = details.querySelector("[data-multiselect-search-wrap]");
  const search = details.querySelector("[data-multiselect-search]");
  const chips = details.querySelector("[data-multiselect-chips]");
  const empty = details.querySelector("[data-multiselect-empty]");
  const emptyLabel = details.dataset.multiselectEmptyLabel || "";
  const options = Array.from(details.querySelectorAll("[data-multiselect-option]"));

  function checkboxOf(option) {
    return option.querySelector('input[type="checkbox"]');
  }

  function labelOf(option, checkbox) {
    const label = option.querySelector(".multiselect-option-label");
    return (label ? label.textContent : checkbox.value).trim();
  }

  function selectedOptions() {
    return options
      .map((option) => ({ option, checkbox: checkboxOf(option) }))
      .filter((item) => item.checkbox && item.checkbox.checked);
  }

  function updateSummary() {
    const labels = selectedOptions().map(({ option, checkbox }) => labelOf(option, checkbox));
    summaryValue.textContent = labels.length ? labels.join(", ") : emptyLabel;
    summaryValue.title = summaryValue.textContent;
  }

  function focusAfterRemove(removedIndex, option, checkbox) {
    const remainingRemoves = chips
      ? Array.from(chips.querySelectorAll(".multiselect-chip-remove"))
      : [];
    const nextChip = remainingRemoves[removedIndex] || remainingRemoves[removedIndex - 1];
    if (nextChip) {
      nextChip.focus();
      return;
    }
    if (!option.hidden) {
      checkbox.focus();
      return;
    }
    if (search && searchWrap && !searchWrap.hidden) {
      search.focus();
    } else {
      summary.focus();
    }
  }

  function updateChips() {
    if (!chips) return;
    chips.textContent = "";
    const chosen = selectedOptions();
    chosen.forEach(({ option, checkbox }, index) => {
      const labelText = labelOf(option, checkbox);
      const chip = document.createElement("span");
      chip.className = "multiselect-chip";
      const text = document.createElement("span");
      text.textContent = labelText;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "multiselect-chip-remove";
      remove.setAttribute("aria-label", `Убрать: ${labelText}`);
      remove.textContent = "×";
      remove.addEventListener("click", () => {
        checkbox.checked = false;
        updateSummary();
        updateChips();
        focusAfterRemove(index, option, checkbox);
      });
      chip.append(text, remove);
      chips.append(chip);
    });
    chips.hidden = chosen.length === 0;
  }

  function filterOptions() {
    const query = normalizeFilterText(search ? search.value : "");
    let visible = 0;
    options.forEach((option) => {
      const haystack = normalizeFilterText(option.dataset.search || option.textContent || "");
      const matches = !query || haystack.includes(query);
      option.hidden = !matches;
      if (matches) visible += 1;
    });
    if (empty) empty.hidden = !query || visible > 0;
  }

  if (searchWrap) searchWrap.hidden = false;
  if (chips) chips.hidden = false;
  if (search) search.addEventListener("input", filterOptions);

  details.addEventListener("change", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLInputElement) || target.type !== "checkbox") return;
    updateSummary();
    updateChips();
  });

  details.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !details.open) return;
    event.preventDefault();
    details.open = false;
    summary.focus();
  });

  details.addEventListener("toggle", () => {
    if (details.open) return;
    if (search) search.value = "";
    filterOptions();
  });

  // Клик мышью/касанием не должен схлопывать панель в момент mousedown: иначе
  // кнопка под курсором сдвинется до mouseup и клик не сработает.
  let pointerDown = false;
  document.addEventListener("pointerdown", () => {
    pointerDown = true;
  }, true);
  document.addEventListener("pointerup", () => {
    pointerDown = false;
  }, true);
  document.addEventListener("pointercancel", () => {
    pointerDown = false;
  }, true);

  details.addEventListener("focusout", (event) => {
    if (!details.open) return;
    const next = event.relatedTarget;
    const path = typeof event.composedPath === "function" ? event.composedPath() : [];
    if (next && (path.includes(next) || (next instanceof Node && details.contains(next)))) return;
    if (next) {
      if (!pointerDown) details.open = false;
      return;
    }
    const active = document.activeElement;
    if (active && details.contains(active)) return;
    if (active && active !== document.body) {
      if (!pointerDown) details.open = false;
      return;
    }
    // relatedTarget пуст при удалении узла/уходе в никуда: проверяем после переноса фокуса,
    // чтобы удаление чипа не закрыло панель до focusAfterRemove().
    if (typeof setTimeout !== "function") {
      details.open = false;
      return;
    }
    if (!pointerDown) {
      setTimeout(() => {
        if (!details.open) return;
        const focused = document.activeElement;
        if (focused && details.contains(focused)) return;
        details.open = false;
      }, 0);
    }
  });

  document.addEventListener("click", (event) => {
    if (!details.open) return;
    const path = typeof event.composedPath === "function" ? event.composedPath() : [];
    const clickedInside =
      path.includes(details) || (event.target instanceof Node && details.contains(event.target));
    if (clickedInside) return;
    details.open = false;
    const active = document.activeElement;
    if (!active || active === document.body || details.contains(active)) {
      summary.focus();
    }
  });

  updateSummary();
  updateChips();
  filterOptions();
}

function initRecipeFilters() {
  document.querySelectorAll("[data-multiselect]").forEach(initRecipeMultiselect);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initRecipeFilters);
} else {
  initRecipeFilters();
}
