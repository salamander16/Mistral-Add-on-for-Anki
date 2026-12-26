// Run with: node tests/panel_smoke.js
// Exercises panel.js without Anki or third-party packages.
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

function escapeText(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

class ClassList {
  constructor(element) { this.element = element; }
  names() { return this.element.className.split(/\s+/).filter(Boolean); }
  add(name) {
    const names = new Set(this.names());
    names.add(name);
    this.element.className = Array.from(names).join(" ");
  }
  contains(name) { return this.names().includes(name); }
}

class Element {
  constructor(tagName, isText = false) {
    this.tagName = tagName;
    this.isText = isText;
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.className = "";
    this.classList = new ClassList(this);
    this.hidden = false;
    this.disabled = false;
    this.textContent = "";
    this.value = "";
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.parentNode = null;
    this._innerHTML = "";
  }
  set innerHTML(value) {
    this._innerHTML = String(value);
    for (const child of this.children) { child.parentNode = null; }
    this.children = [];
  }
  get innerHTML() {
    if (this.children.length === 1 && this.children[0].isText) {
      return escapeText(this.children[0].textContent);
    }
    return this._innerHTML;
  }
  appendChild(child) {
    this.children.push(child);
    child.parentNode = this;
    this._innerHTML = "";
    return child;
  }
  remove() {
    if (!this.parentNode) { return; }
    const index = this.parentNode.children.indexOf(this);
    if (index >= 0) { this.parentNode.children.splice(index, 1); }
    this.parentNode = null;
  }
  get lastChild() { return this.children[this.children.length - 1] || null; }
  querySelectorAll(selector) {
    assert.strictEqual(selector, ".msg.explanation");
    const matches = [];
    function walk(element) {
      for (const child of element.children) {
        if (child.classList.contains("msg") && child.classList.contains("explanation")) {
          matches.push(child);
        }
        walk(child);
      }
    }
    walk(this);
    return matches;
  }
}

const elements = {};
for (const id of ["status", "messages", "welcome", "input", "regenerate-btn"]) {
  elements[id] = new Element("div");
}
elements["regenerate-btn"].hidden = true;

global.document = {
  getElementById(id) {
    if (!elements[id]) { throw new Error("Unexpected element requested: " + id); }
    return elements[id];
  },
  createElement(tagName) { return new Element(tagName); },
  createTextNode(text) {
    const node = new Element("#text", true);
    node.textContent = String(text);
    return node;
  },
};
const bridgeCommands = [];
const scheduledCallbacks = [];
global.window = { MathJax: null, console };
global.pycmd = function (command) { bridgeCommands.push(command); };
global.setTimeout = function (callback, delay) {
  scheduledCallbacks.push({ callback, delay });
  return scheduledCallbacks.length;
};

const panelPath = path.join(__dirname, "..", "mistral_tutor", "web", "panel.js");
vm.runInThisContext(fs.readFileSync(panelPath, "utf8"), { filename: panelPath });

const messages = elements.messages;
const regenerate = elements["regenerate-btn"];

// Even if an old caller passes a second explanation argument, card load ignores it.
loadConversation("[]", JSON.stringify({ side: "question", text: "must not appear" }));
assert.strictEqual(messages.children.length, 0);
assert.strictEqual(regenerate.hidden, true);

// Stored output is an ordinary assistant message, shown only on demand.
appendMessage("user", "keep this question");
showExplanation("question", "first explanation");
assert.strictEqual(messages.children.length, 2);
assert(messages.children[1].classList.contains("assistant"));
assert(messages.children[1].classList.contains("explanation"));
assert(messages.children[1].lastChild.innerHTML.includes("first explanation"));
assert.strictEqual(regenerate.hidden, false);

// Pressing Explain again replaces only the explanation, not ordinary chat.
showExplanation("question", "second explanation");
assert.strictEqual(messages.children.length, 2);
assert(messages.children[0].classList.contains("user"));
assert(messages.children[1].lastChild.innerHTML.includes("second explanation"));

// Fresh output streams through the same renderer and finishes as one message.
beginExplanationStream("answer");
renderExplanationToken("streamed ");
renderExplanationToken("answer");
finishStreaming();
assert.strictEqual(messages.children.length, 2);
assert.strictEqual(messages.children[1].lastChild.dataset.raw, "streamed answer");
assert(messages.children[1].classList.contains("assistant"));
assert.strictEqual(regenerate.hidden, false);

clearChat();
assert.strictEqual(messages.children.length, 0);
assert.strictEqual(regenerate.hidden, true);

// The typed message and typing indicator exist before Python is called.
elements.input.value = "  hello tutor  ";
sendUserMessage();
assert.strictEqual(elements.input.value, "");
assert.strictEqual(messages.children.length, 2);
assert(messages.children[0].classList.contains("user"));
assert(messages.children[0].lastChild.innerHTML.includes("hello tutor"));
assert(messages.children[1].classList.contains("assistant"));
assert.strictEqual(bridgeCommands.length, 0);
assert.strictEqual(scheduledCallbacks.length, 1);
assert.strictEqual(scheduledCallbacks[0].delay, 0);

scheduledCallbacks.shift().callback();
assert.deepStrictEqual(bridgeCommands, ["send:hello tutor"]);

// Blank input neither renders nor schedules bridge work.
sendUserMessage();
assert.strictEqual(messages.children.length, 2);
assert.strictEqual(scheduledCallbacks.length, 0);
assert.strictEqual(bridgeCommands.length, 1);

console.log("panel JavaScript smoke tests passed");
