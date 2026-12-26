// Mistral Tutor chat UI (ChatUI in the class diagram).
// Runs inside the AnkiWebView. JS -> Python via the pycmd bridge;
// Python -> JS via webview.eval() calling the functions below.

var currentAssistantEl = null;
var streaming = false;
var streamingExplanation = false;

function pycmdSafe(cmd) {
  // Anki injects pycmd into the webview page.
  if (typeof pycmd === "function") { pycmd(cmd); }
}

function escapeHtml(text) {
  var div = document.createElement("div");
  div.appendChild(document.createTextNode(text));
  return div.innerHTML;
}

// Placeholder marker for extracted spans (private-use char, so it
// survives HTML escaping and the newline/bold passes untouched).
var SPAN = "\uE000";

// Minimal formatting: escape HTML, fenced code blocks, inline code, bold,
// newlines — and LaTeX math. Math spans (\(...\), \[...\], $$...$$) are
// extracted BEFORE the other passes so <br>/<strong> insertions cannot
// split an expression apart; MathJax typesets them once the message is
// complete (see typesetMath). Code blocks are extracted first so math
// inside code is never typeset.
function formatText(text) {
  var escaped = escapeHtml(text);
  var codeBlocks = [];
  var math = [];
  escaped = escaped.replace(/```(\w*)\n([\s\S]*?)```/g, function (m, lang, code) {
    codeBlocks.push("<pre><code>" + code + "</code></pre>");
    return SPAN + "C" + (codeBlocks.length - 1) + SPAN;
  });
  // Display math first so inline math nested inside it stays intact.
  [/\\\[([\s\S]*?)\\\]/g, /\$\$([\s\S]*?)\$\$/g, /\\\(([\s\S]*?)\\\)/g].forEach(function (re) {
    escaped = escaped.replace(re, function (m) {
      math.push(m);
      return SPAN + "M" + (math.length - 1) + SPAN;
    });
  });
  escaped = escaped.replace(/`([^`]+)`/g, "<code>$1</code>");
  escaped = escaped.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  escaped = escaped.replace(/\n/g, "<br>");
  escaped = escaped.replace(/\uE000M(\d+)\uE000/g, function (m, i) { return math[+i]; });
  escaped = escaped.replace(/\uE000C(\d+)\uE000/g, function (m, i) { return codeBlocks[+i]; });
  return escaped;
}

// Typeset the math in a finished element. Called when messages complete,
// never per streamed token (that would be slow and split expressions).
function typesetMath(el) {
  if (el && window.MathJax && MathJax.typesetPromise) {
    MathJax.typesetPromise([el]).catch(function (err) {
      if (window.console) { console.error("MathJax:", err); }
    });
  }
}

function setStatus(text) {
  document.getElementById("status").textContent = text || "";
}

function updateEmptyState() {
  var messages = document.getElementById("messages");
  var explanation = document.getElementById("explanation");
  var explanationOpen = explanation.style.display === "block";
  document.getElementById("welcome").hidden =
    messages.children.length > 0 || explanationOpen;
}

function setIdle() {
  setStatus("Not reviewing a card right now.");
  document.getElementById("input").disabled = true;
  streaming = false;
  currentAssistantEl = null;
}

function appendMessage(role, text) {
  var messages = document.getElementById("messages");
  var el = document.createElement("div");
  el.className = "msg " + role;
  var roleEl = document.createElement("span");
  roleEl.className = "role";
  roleEl.textContent = role === "user" ? "You" : "Mistral";
  var body = document.createElement("div");
  body.innerHTML = formatText(text);
  el.appendChild(roleEl);
  el.appendChild(body);
  messages.appendChild(el);
  updateEmptyState();
  messages.scrollTop = messages.scrollHeight;
  typesetMath(el);
  return el;
}

function beginAssistantMessage() {
  currentAssistantEl = appendMessage("assistant", "");
  streaming = true;
  setStatus("Mistral is typing…");
}

function renderToken(text) {
  if (!streaming || !currentAssistantEl) { beginAssistantMessage(); }
  var body = currentAssistantEl.lastChild;
  var raw = (body.dataset.raw || "") + text;
  body.dataset.raw = raw;
  body.innerHTML = formatText(raw);
  var messages = document.getElementById("messages");
  messages.scrollTop = messages.scrollHeight;
}

function finishStreaming() {
  // Typeset once streaming ends (chat message and explanation box).
  if (currentAssistantEl) { typesetMath(currentAssistantEl); }
  if (streamingExplanation) { typesetMath(document.getElementById("expl-body")); }
  streaming = false;
  streamingExplanation = false;
  currentAssistantEl = null;
  setStatus("");
}

function beginExplanationStream(side) {
  var box = document.getElementById("explanation");
  document.getElementById("expl-header").textContent =
    "Explanation (" + side + " side) — generating…";
  var body = document.getElementById("expl-body");
  body.dataset.raw = "";
  body.innerHTML = "";
  box.style.display = "block";
  updateEmptyState();
  streamingExplanation = true;
}

function renderExplanationToken(text) {
  if (!streamingExplanation) { return; }
  var body = document.getElementById("expl-body");
  var raw = (body.dataset.raw || "") + text;
  body.dataset.raw = raw;
  body.innerHTML = formatText(raw);
}

function sendUserMessage() {
  var input = document.getElementById("input");
  var text = input.value.trim();
  if (!text) { return; }
  input.value = "";
  input.disabled = false;
  appendMessage("user", text);
  beginAssistantMessage();
  pycmdSafe("send:" + text);
}

function onStopClicked() {
  pycmdSafe("stop");
  finishStreaming();
  setStatus("Stopped.");
}

function onSettingsClicked() {
  pycmdSafe("settings");
}

function onClearClicked() {
  // Clears the chat only; stored explanations are kept (R3).
  pycmdSafe("clear");
}

function clearChat() {
  document.getElementById("messages").innerHTML = "";
  hideExplanation();
  finishStreaming();
}

function onRegenerateClicked() {
  pycmdSafe("regenerate");
  setStatus("Regenerating explanation…");
}

function showExplanation(side, text) {
  var box = document.getElementById("explanation");
  document.getElementById("expl-header").textContent =
    "Stored explanation (" + side + " side)";
  var body = document.getElementById("expl-body");
  body.dataset.raw = text;
  body.innerHTML = formatText(text);
  box.style.display = "block";
  updateEmptyState();
  typesetMath(body);
  finishStreaming();
}

function hideExplanation() {
  document.getElementById("explanation").style.display = "none";
  updateEmptyState();
}

function loadConversation(messagesJson, explanationJson) {
  clearChat();
  document.getElementById("input").disabled = false;
  var messages = JSON.parse(messagesJson || "[]");
  if (messages.length > 0) {
    // Previous conversation, collapsed at the top (R1).
    var details = document.createElement("details");
    details.className = "history";
    var summary = document.createElement("summary");
    summary.textContent = "Previous conversation (" + messages.length + " messages)";
    details.appendChild(summary);
    messages.forEach(function (m) {
      var el = document.createElement("div");
      el.className = "msg " + m.role;
      el.innerHTML = formatText(m.content);
      details.appendChild(el);
    });
    document.getElementById("messages").appendChild(details);
    typesetMath(details);
  }
  var explanation = JSON.parse(explanationJson || "null");
  if (explanation) {
    showExplanation(explanation.side, explanation.text);
  }
  updateEmptyState();
  setStatus("");
}
