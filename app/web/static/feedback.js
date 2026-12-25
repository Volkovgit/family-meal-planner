"use strict";
(function () {
  const mobile = window.matchMedia("(max-width: 720px)");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  async function submitVote(form) {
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
          "Accept": "text/html",
        },
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error(`vote failed: ${response.status}`);
      const html = await response.text();
      const next = new DOMParser().parseFromString(html, "text/html");
      const main = document.querySelector("main#main-content");
      const nextMain = next.querySelector("main#main-content");
      if (!main || !nextMain) throw new Error("missing main content");
      const scrollY = window.scrollY;
      const imported = document.importNode(nextMain, true);
      imported.querySelectorAll("script").forEach((script) => script.remove());
      main.replaceChildren(...Array.from(imported.childNodes));
      const finalUrl = new URL(response.url, window.location.href);
      if (finalUrl.origin === window.location.origin) {
        window.history.replaceState(null, "", finalUrl.pathname + finalUrl.search + finalUrl.hash);
      }
      window.scrollTo(0, scrollY);
      setup();
      focusAfterSwap(main);
    } catch (error) {
      form.submit();
    }
  }

  // P1-04: после fetch-замены main старый фокус исчезает вместе с узлом;
  // возвращаем его на новую карточку (или первое действие), не двигая скролл.
  function focusAfterSwap(root) {
    if (!root) return;
    const card = root.querySelector("[data-feedback-card]");
    const action = root.querySelector(
      "a[href], button:not([disabled]), input:not([type='hidden']):not([disabled]), select:not([disabled]), textarea:not([disabled])"
    );
    const target = card || action || root;
    if (target === card && !card.hasAttribute("tabindex")) {
      card.setAttribute("tabindex", "-1");
    }
    if (typeof target.focus === "function") {
      target.focus({ preventScroll: true });
    }
  }

  function setup() {
    const card = document.querySelector("[data-feedback-card]");
    if (!card) return;
    const forms = new Map(
      Array.from(document.querySelectorAll("[data-feedback-form]"))
        .map((form) => [form.dataset.feedbackForm, form])
    );
    const likeForm = forms.get("like");
    const dislikeForm = forms.get("dislike");
    if (!likeForm || !dislikeForm) return;

    let pointerId = null;
    let startX = 0;
    let startY = 0;
    let deltaX = 0;
    let dragging = false;
    let submitting = false;

    function reset() {
      dragging = false;
      pointerId = null;
      deltaX = 0;
      card.classList.remove("is-dragging", "is-like", "is-dislike");
      card.style.transform = "";
    }

    function finishSwipe(direction) {
      if (submitting) return;
      submitting = true;
      const form = direction === "like" ? likeForm : dislikeForm;
      if (reducedMotion.matches) {
        submitVote(form);
        return;
      }
      let sent = false;
      const send = () => {
        if (sent) return;
        sent = true;
        submitVote(form);
      };
      card.classList.remove("is-dragging");
      card.style.transform = direction === "like"
        ? "translateX(120%) rotate(18deg)"
        : "translateX(-120%) rotate(-18deg)";
      card.style.opacity = "0";
      card.addEventListener("transitionend", send, { once: true });
      window.setTimeout(send, 260);
    }

    forms.forEach((form) => {
      form.addEventListener("submit", (event) => {
        if (!mobile.matches) return;
        event.preventDefault();
        if (submitting) return;
        submitting = true;
        submitVote(form);
      });
    });

    card.addEventListener("pointerdown", (event) => {
      if (!mobile.matches || submitting || event.pointerType === "mouse") return;
      if (event.target.closest("a, button, input, label")) return;
      dragging = true;
      pointerId = event.pointerId;
      startX = event.clientX;
      startY = event.clientY;
      deltaX = 0;
      card.classList.add("is-dragging");
      try {
        card.setPointerCapture(event.pointerId);
      } catch (error) {
        // Синтетические события и старые браузеры могут не поддерживать захват.
      }
    });

    card.addEventListener("pointermove", (event) => {
      if (!dragging || event.pointerId !== pointerId) return;
      const dx = event.clientX - startX;
      const dy = event.clientY - startY;
      if (Math.abs(dy) > Math.abs(dx) && Math.abs(dy) > 16) {
        reset();
        return;
      }
      deltaX = dx;
      const angle = Math.max(-14, Math.min(14, dx / 14));
      card.style.transform = `translateX(${dx}px) rotate(${angle}deg)`;
      card.classList.toggle("is-like", dx > 16);
      card.classList.toggle("is-dislike", dx < -16);
    });

    card.addEventListener("pointerup", (event) => {
      if (!dragging || event.pointerId !== pointerId) return;
      const dx = deltaX;
      const threshold = Math.min(150, Math.max(70, card.offsetWidth * 0.28));
      dragging = false;
      pointerId = null;
      if (dx >= threshold) finishSwipe("like");
      else if (dx <= -threshold) finishSwipe("dislike");
      else reset();
    });

    card.addEventListener("pointercancel", reset);
  }

  setup();
})();
