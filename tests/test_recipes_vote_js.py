"""Регрессия голосования /recipes: фокус после fetch и счётчик избранного (P09/P11).

Реальный ``app/web/static/recipes.js`` запускается в минимальном Node-harness:
disabled у сфокусированной кнопки сбрасывает фокус на body, после ответа фокус
возвращается на нажатую кнопку (если он не ушёл из карточки); счётчик
«избранное: N» меняется на дельту состояния карточки; при ошибке — form.submit().
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

RECIPES_JS = Path(__file__).resolve().parents[1] / "app" / "web" / "static" / "recipes.js"


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js недоступен")
    return node


_NODE_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

class FakeNode {
  constructor(tagName) {
    this.tagName = tagName.toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.attributes = new Map();
    this.dataset = {};
    this.className = "";
    this.listeners = new Map();
    this._textContent = "";
    this._disabled = false;
    this.lastFocusOptions = null;
  }

  set textContent(value) {
    this._textContent = String(value);
  }

  get textContent() {
    if (this.children.length === 0) return this._textContent;
    return this._textContent + this.children.map((child) => child.textContent).join("");
  }

  append(child) {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }

  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }

  get disabled() {
    return this._disabled;
  }

  set disabled(value) {
    const next = Boolean(value);
    if (next && document.activeElement === this) {
      document.activeElement = document.body;
    }
    this._disabled = next;
  }

  contains(node) {
    if (node === this) return true;
    return this.children.some((child) => child.contains(node));
  }

  matches(selector) {
    if (selector === "button") return this.tagName === "BUTTON";
    if (selector === "input") return this.tagName === "INPUT";
    if (selector === ".recipe-card") return this.className.split(/\s+/).includes("recipe-card");
    if (selector === "[data-recipe-vote]") return "recipeVote" in this.dataset;
    if (selector === "[data-recipe-vote] button") {
      return this.tagName === "BUTTON" && this.closest("[data-recipe-vote]") !== null;
    }
    if (selector === "[data-multiselect]") return false;
    const attrMatch = /^(input|label|button)?\[([a-z-]+)="([^"]*)"\]$/.exec(selector);
    if (attrMatch) {
      const [, tag, attr, value] = attrMatch;
      if (tag && this.tagName !== tag.toUpperCase()) return false;
      return this.getAttribute(attr) === value;
    }
    throw new Error(`unsupported selector: ${selector}`);
  }

  closest(selector) {
    let node = this;
    while (node) {
      if (node.matches(selector)) return node;
      node = node.parentNode;
    }
    return null;
  }

  querySelectorAll(selector) {
    const found = [];
    const visit = (node) => {
      for (const child of node.children) {
        if (child.matches(selector)) found.push(child);
        visit(child);
      }
    };
    visit(this);
    return found;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }

  focus(options) {
    this.lastFocusOptions = options || null;
    document.activeElement = this;
  }
}

const docListeners = new Map();
const document = {
  body: new FakeNode("body"),
  documentElement: new FakeNode("html"),
  activeElement: null,
  readyState: "complete",
  addEventListener(type, handler) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(handler);
  },
  createElement(tagName) {
    return new FakeNode(tagName);
  },
  querySelector(selector) {
    return this.body.querySelector(selector);
  },
  querySelectorAll(selector) {
    return this.body.querySelectorAll(selector);
  },
};
document.activeElement = document.body;

class FakeFormData {
  constructor(form) {
    this.fields = {};
    for (const input of form.querySelectorAll("input")) {
      const name = input.getAttribute("name");
      if (name) this.fields[name] = input.value || "";
    }
  }
}

class FakeURLSearchParams {
  constructor(init) {
    this.init = init;
  }
}

function makeInput(name, value) {
  const input = new FakeNode("input");
  input.setAttribute("type", "hidden");
  input.setAttribute("name", name);
  input.value = value;
  return input;
}

function makeButton(verdict, pressed) {
  const button = new FakeNode("button");
  button.setAttribute("type", "submit");
  button.setAttribute("data-verdict", verdict);
  button.setAttribute("aria-pressed", String(pressed));
  button.dataset.verdict = verdict;
  return button;
}

const label = new FakeNode("label");
label.setAttribute("for", "recipes-liked");
label.textContent = "Мне нравится (избранное: 2)";
document.body.append(label);

const card = new FakeNode("article");
card.className = "recipe-card";

function buildVoteForm(verdict, pressed) {
  const form = new FakeNode("form");
  form.dataset.recipeVote = "";
  form.setAttribute("action", "/feedback/vote");
  form.setAttribute("method", "post");
  form.action = "/feedback/vote";
  form.append(makeInput("csrf_token", "token"));
  form.append(makeInput("recipe_id", "42"));
  form.append(makeInput("verdict", verdict));
  form.append(makeInput("source", "recipes"));
  const button = makeButton(verdict, pressed);
  form.append(button);
  form.submit = () => { form.submitted = true; };
  return { form, button };
}

const likeParts = buildVoteForm("like", false);
const dislikeParts = buildVoteForm("dislike", false);
const likeForm = likeParts.form;
const dislikeForm = dislikeParts.form;
const likeButton = likeParts.button;
const dislikeButton = dislikeParts.button;
card.append(likeForm);
card.append(dislikeForm);
document.body.append(card);

let fetchMode = "ok";
let fetchDeferred = false;
let pendingFetch = null;
const fetchCalls = [];

function fakeFetch(url, options) {
  fetchCalls.push({
    url,
    options,
    disabledDuringFetch: [likeButton.disabled, dislikeButton.disabled],
    activeDuringFetch: document.activeElement,
  });
  if (fetchDeferred) {
    return new Promise((resolve, reject) => {
      pendingFetch = { resolve, reject };
    });
  }
  if (fetchMode === "http500") return Promise.resolve({ ok: false, status: 500 });
  if (fetchMode === "reject") return Promise.reject(new Error("network"));
  return Promise.resolve({ ok: true, status: 303 });
}

const source = fs.readFileSync(process.argv[2], "utf-8");
vm.runInNewContext(source, {
  document,
  window: { fetch: fakeFetch },
  fetch: fakeFetch,
  FormData: FakeFormData,
  URLSearchParams: FakeURLSearchParams,
  Node: FakeNode,
  console,
});

function assertCardState(expected) {
  assert.strictEqual(likeButton.getAttribute("aria-pressed"), String(expected.like));
  assert.strictEqual(dislikeButton.getAttribute("aria-pressed"), String(expected.dislike));
  assert.strictEqual(label.textContent, expected.label);
  assert.strictEqual(likeButton.disabled, false);
  assert.strictEqual(dislikeButton.disabled, false);
  assert.strictEqual(card.dataset.voting, undefined);
}

async function dispatchVote(button, options = {}) {
  document.activeElement = options.focus === false ? document.body : button;
  const event = {
    target: button,
    submitter: options.submitter === undefined ? button : options.submitter,
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
  };
  for (const handler of docListeners.get("submit") || []) {
    await handler(event);
  }
  return event;
}

async function main() {
  // 1. Клавиатурный лайк: фокус возвращается на кнопку, счётчик +1.
  const first = await dispatchVote(likeButton);
  assert.strictEqual(first.defaultPrevented, true);
  assert.strictEqual(fetchCalls.length, 1);
  assert.strictEqual(fetchCalls[0].url, "/feedback/vote");
  assert.strictEqual(fetchCalls[0].options.method, "POST");
  assert.deepStrictEqual(fetchCalls[0].disabledDuringFetch, [true, true]);
  assert.strictEqual(fetchCalls[0].activeDuringFetch, document.body);
  assert.strictEqual(document.activeElement, likeButton);
  assert.strictEqual(likeButton.lastFocusOptions.preventScroll, true);
  assertCardState({ like: true, dislike: false, label: "Мне нравится (избранное: 3)" });

  // 2. Клик мышью по «Не нравится»: фокус на ней, счётчик -1.
  await dispatchVote(dislikeButton);
  assert.strictEqual(document.activeElement, dislikeButton);
  assert.strictEqual(dislikeButton.lastFocusOptions.preventScroll, true);
  assertCardState({ like: false, dislike: true, label: "Мне нравится (избранное: 2)" });

  // 3. Повторное переключение dislike -> like: счётчик снова +1.
  await dispatchVote(likeButton);
  assert.strictEqual(document.activeElement, likeButton);
  assertCardState({ like: true, dislike: false, label: "Мне нравится (избранное: 3)" });

  // 4. Повторный like без смены вердикта: счётчик не меняется, фокус на кнопке.
  await dispatchVote(likeButton);
  assert.strictEqual(document.activeElement, likeButton);
  assertCardState({ like: true, dislike: false, label: "Мне нравится (избранное: 3)" });

  // 5. Клик, когда фокус не на кнопке (submitter задан): берём нажатую кнопку.
  await dispatchVote(dislikeButton, { focus: false });
  assert.strictEqual(document.activeElement, dislikeButton);
  assertCardState({ like: false, dislike: true, label: "Мне нравится (избранное: 2)" });

  // 6. Пока идёт запрос, пользователь увёл фокус из карточки — не перехватываем.
  fetchDeferred = true;
  const pending = dispatchVote(likeButton);
  assert.ok(pendingFetch);
  assert.strictEqual(likeButton.disabled, true);
  assert.strictEqual(dislikeButton.disabled, true);
  assert.strictEqual(document.activeElement, document.body);
  assert.strictEqual(label.textContent, "Мне нравится (избранное: 2)");
  const outside = new FakeNode("button");
  document.body.append(outside);
  document.activeElement = outside;
  pendingFetch.resolve({ ok: true, status: 303 });
  await pending;
  assert.strictEqual(document.activeElement, outside);
  assertCardState({ like: true, dislike: false, label: "Мне нравится (избранное: 3)" });
  fetchDeferred = false;
  pendingFetch = null;

  // 7. Ошибка HTTP: fallback на form.submit(), состояние и счётчик не тронуты.
  fetchMode = "http500";
  await dispatchVote(dislikeButton);
  assert.strictEqual(dislikeForm.submitted, true);
  assert.strictEqual(likeForm.submitted, undefined);
  assert.strictEqual(likeButton.disabled, false);
  assert.strictEqual(dislikeButton.disabled, false);
  assert.strictEqual(card.dataset.voting, undefined);
  assert.strictEqual(likeButton.getAttribute("aria-pressed"), "true");
  assert.strictEqual(dislikeButton.getAttribute("aria-pressed"), "false");
  assert.strictEqual(label.textContent, "Мне нравится (избранное: 3)");
  fetchMode = "ok";
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
"""


def test_recipes_vote_restores_focus_and_updates_liked_counter(tmp_path: Path) -> None:
    script = tmp_path / "check_recipes_vote.js"
    script.write_text(_NODE_HARNESS, encoding="utf-8")
    result = subprocess.run(
        [_node(), str(script), str(RECIPES_JS)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
