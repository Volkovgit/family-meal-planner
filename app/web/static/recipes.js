"use strict";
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
  const buttons = card.querySelectorAll("[data-recipe-vote] button");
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
  } catch (error) {
    form.submit();
    return;
  }
  delete card.dataset.voting;
  buttons.forEach((button) => { button.disabled = false; });
});
