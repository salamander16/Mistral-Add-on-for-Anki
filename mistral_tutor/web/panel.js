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

// Minimal formatting: escape HTML, fenced code blocks, inline code, bold,
// and newlines. LaTeX ($...$) is left untouched for a future MathJax pass.
function formatText(text) {
  var escaped = escapeHtml(text);
  escaped = escaped.replace(/```(\w*)\n([\s\S]*?)```/g, function (m, lang, code) {
    return "<pre><code>" + code + "</code></pre>";
  });
  escaped = escaped.replace(/`([^`]+)`/g, "<code>$1</code>");
  escaped = escaped.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  escaped = escaped.replace(/\n/g, "<br>");
  return escaped;
}

function setStatus(text) {
  document.getElementById("status").textContent = text || "";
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
  messages.scrollTop = messages.scrollHeight;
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
  finishStreaming();
}

function hideExplanation() {
  document.getElementById("explanation").style.display = "none";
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
  }
  var explanation = JSON.parse(explanationJson || "null");
  if (explanation) {
    showExplanation(explanation.side, explanation.text);
  }
  setStatus("");
}
