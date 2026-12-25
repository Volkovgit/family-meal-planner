"""Регрессия мультиселектов /recipes: удаление чипа не закрывает панель.

Реальный ``app/web/static/recipes.js`` запускается в минимальном Node-harness:
клик по «×» снимает чекбокс, обновляет summary/чипы и оставляет details открытым,
фокус переходит на следующий чип/чекбокс; клик вне и Escape закрывают панель.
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
    this.listeners = new Map();
    this.attributes = new Map();
    this.dataset = {};
    this.className = "";
    this.type = "";
    this.value = "";
    this.checked = false;
    this.hidden = false;
    this.title = "";
    this._textContent = "";
  }
  set textContent(value) {
    this._textContent = String(value);
    if (this._textContent === "") {
      for (const child of this.children) child.parentNode = null;
      this.children = [];
    }
  }
  get textContent() {
    return this._textContent + this.children.map((child) => child.textContent).join("");
  }
  append(...nodes) {
    for (const node of nodes) {
      if (node.parentNode) {
        node.parentNode.children = node.parentNode.children.filter((child) => child !== node);
      }
      node.parentNode = this;
      this.children.push(node);
    }
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }
  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }
  contains(node) {
    let current = node;
    while (current) {
      if (current === this) return true;
      current = current.parentNode;
    }
    return false;
  }
  matches(selector) {
    if (selector === "summary") return this.tagName === "SUMMARY";
    if (selector === "[data-multiselect-summary]") return "multiselectSummary" in this.dataset;
    if (selector === "[data-multiselect-search-wrap]") return "multiselectSearchWrap" in this.dataset;
    if (selector === "[data-multiselect-search]") return "multiselectSearch" in this.dataset;
    if (selector === "[data-multiselect-chips]") return "multiselectChips" in this.dataset;
    if (selector === "[data-multiselect-empty]") return "multiselectEmpty" in this.dataset;
    if (selector === "[data-multiselect-option]") return "multiselectOption" in this.dataset;
    if (selector === ".multiselect-option-label") {
      return this.className.split(" ").includes("multiselect-option-label");
    }
    if (selector === ".multiselect-chip-remove") {
      return this.className.split(" ").includes("multiselect-chip-remove");
    }
    if (selector === 'input[type="checkbox"]') return this.tagName === "INPUT" && this.type === "checkbox";
    throw new Error(`unsupported selector: ${selector}`);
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
  focus() {
    document.activeElement = this;
  }
}

const docListeners = new Map();
const timers = [];
function flushTimers() {
  while (timers.length) timers.shift()();
}
let details = null;
const document = {
  body: new FakeNode("body"),
  activeElement: null,
  readyState: "complete",
  addEventListener(type, handler) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(handler);
  },
  createElement(tagName) {
    return new FakeNode(tagName);
  },
  querySelectorAll(selector) {
    if (selector === "[data-multiselect]") return [details];
    throw new Error(`unsupported document selector: ${selector}`);
  },
};
document.activeElement = document.body;

function makeOption(value, label) {
  const option = new FakeNode("label");
  option.dataset.multiselectOption = "";
  option.dataset.search = label.toLowerCase();
  const checkbox = new FakeNode("input");
  checkbox.type = "checkbox";
  checkbox.value = value;
  const text = new FakeNode("span");
  text.className = "multiselect-option-label";
  text.textContent = label;
  option.append(checkbox, text);
  return { option, checkbox };
}

details = new FakeNode("details");
details.open = false;
details.dataset.multiselectEmptyLabel = "Все теги";
const summary = new FakeNode("summary");
const summaryValue = new FakeNode("span");
summaryValue.dataset.multiselectSummary = "";
summaryValue.textContent = "Все теги";
summary.append(summaryValue);
const searchWrap = new FakeNode("div");
searchWrap.dataset.multiselectSearchWrap = "";
searchWrap.hidden = true;
const search = new FakeNode("input");
search.type = "search";
search.dataset.multiselectSearch = "";
searchWrap.append(search);
const chips = new FakeNode("div");
chips.dataset.multiselectChips = "";
chips.hidden = true;
const empty = new FakeNode("p");
empty.dataset.multiselectEmpty = "";
empty.hidden = true;
const soup = makeOption("soup", "Супы");
const salad = makeOption("salad", "Салаты");
soup.checkbox.checked = true;
salad.checkbox.checked = true;
details.append(summary, searchWrap, chips, empty, soup.option, salad.option);

function dispatchClick(target) {
  const path = [];
  let current = target;
  while (current) {
    path.push(current);
    current = current.parentNode;
  }
  path.push(document);
  const event = {
    target,
    detail: 0,
    preventDefault() {},
    composedPath() {
      return path.slice();
    },
  };
  for (const node of path) {
    const handlers = node.listeners ? node.listeners.get("click") || [] : [];
    for (const handler of handlers) handler(event);
  }
  for (const handler of docListeners.get("click") || []) handler(event);
  return event;
}

function dispatchFocusOut(target, relatedTarget) {
  const path = [];
  let current = target;
  while (current) {
    path.push(current);
    current = current.parentNode;
  }
  path.push(document);
  const event = {
    target,
    relatedTarget,
    composedPath() {
      return path.slice();
    },
  };
  for (const node of path) {
    const handlers = node.listeners ? node.listeners.get("focusout") || [] : [];
    for (const handler of handlers) handler(event);
  }
}

const source = fs.readFileSync(process.argv[2], "utf8");
vm.runInNewContext(source, {
  document,
  Node: FakeNode,
  HTMLInputElement: FakeNode,
  console,
  setTimeout: (handler) => {
    timers.push(handler);
    return timers.length;
  },
});

assert.strictEqual(summaryValue.textContent, "Супы, Салаты");
let removes = chips.querySelectorAll(".multiselect-chip-remove");
assert.strictEqual(removes.length, 2);
assert.strictEqual(removes[0].tagName, "BUTTON");
assert.strictEqual(removes[0].type, "button");
assert.strictEqual(removes[0].getAttribute("aria-label"), "Убрать: Супы");

// Удаление первого чипа: панель остаётся открытой, фокус — на следующем чипе.
details.open = true;
dispatchClick(removes[0]);
assert.strictEqual(soup.checkbox.checked, false);
assert.strictEqual(details.open, true);
assert.strictEqual(summaryValue.textContent, "Салаты");
removes = chips.querySelectorAll(".multiselect-chip-remove");
assert.strictEqual(removes.length, 1);
assert.strictEqual(removes[0].getAttribute("aria-label"), "Убрать: Салаты");
assert.strictEqual(document.activeElement, removes[0]);

// Удаление последнего чипа: панель открыта, фокус — на освободившемся чекбоксе.
dispatchClick(removes[0]);
assert.strictEqual(salad.checkbox.checked, false);
assert.strictEqual(details.open, true);
assert.strictEqual(summaryValue.textContent, "Все теги");
assert.strictEqual(chips.hidden, true);
assert.strictEqual(document.activeElement, salad.checkbox);

// Клик внутри панели (например, по summary/чекбоксу) не закрывает её.
details.open = true;
dispatchClick(summary);
assert.strictEqual(details.open, true);

// Клик вне панели закрывает её и возвращает фокус на summary.
details.open = true;
document.activeElement = soup.checkbox;
dispatchClick(document.body);
assert.strictEqual(details.open, false);
assert.strictEqual(document.activeElement, summary);

// Клик по внешнему фокусуемому элементу не крадёт у него фокус.
const outsideButton = new FakeNode("button");
document.body.append(outsideButton);
details.open = true;
document.activeElement = outsideButton;
dispatchClick(outsideButton);
assert.strictEqual(details.open, false);
assert.strictEqual(document.activeElement, outsideButton);

// Escape закрывает панель и возвращает фокус на summary.
details.open = true;
document.activeElement = soup.checkbox;
const keyEvent = {
  key: "Escape",
  prevented: false,
  preventDefault() {
    this.prevented = true;
  },
};
for (const handler of details.listeners.get("keydown") || []) handler(keyEvent);
assert.strictEqual(keyEvent.prevented, true);
assert.strictEqual(details.open, false);
assert.strictEqual(document.activeElement, summary);

// P20: уход фокуса за пределы details (Tab/Shift+Tab) закрывает открытую панель.
details.open = true;
document.activeElement = outsideButton;
dispatchFocusOut(soup.checkbox, outsideButton);
assert.strictEqual(details.open, false);
assert.strictEqual(document.activeElement, outsideButton);

// Переход фокуса внутри details (чекбокс/чип/поиск) панель не закрывает.
details.open = true;
document.activeElement = salad.checkbox;
dispatchFocusOut(soup.checkbox, salad.checkbox);
assert.strictEqual(details.open, true);

// relatedTarget пуст при удалении чипа, но фокус уже перенесён внутрь — панель остаётся.
details.open = true;
document.activeElement = summary;
dispatchFocusOut(soup.checkbox, null);
flushTimers();
assert.strictEqual(details.open, true);

// relatedTarget пуст, фокус ушёл на body: закрываем после отложенной проверки activeElement.
details.open = true;
document.activeElement = document.body;
dispatchFocusOut(soup.checkbox, null);
flushTimers();
assert.strictEqual(details.open, false);

// relatedTarget пуст, фокус уже на внешнем элементе: закрываем сразу.
details.open = true;
document.activeElement = outsideButton;
dispatchFocusOut(soup.checkbox, null);
assert.strictEqual(details.open, false);
assert.strictEqual(document.activeElement, outsideButton);
"""


def test_recipes_multiselect_remove_chip_keeps_panel_open(tmp_path: Path) -> None:
    script = tmp_path / "check_recipes_multiselect.js"
    script.write_text(_NODE_HARNESS, encoding="utf-8")
    result = subprocess.run(
        [_node(), str(script), str(RECIPES_JS)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
