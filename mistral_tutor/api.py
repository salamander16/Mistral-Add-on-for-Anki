"""Mistral API worker: background QThread calling the Chat Completions API
with stream=True.

- Assembles system prompt + CONTEXT block + replayed history.
- Streams tokens back via Qt signals so Anki never freezes.
- On HTTP 429: automatic retry with exponential backoff and a friendly
  retry notice (retryNotice signal). Connection/API errors are reported via
  errorOccurred without blocking the UI.
- The API key is read from Config at request time, used only in the
  Authorization header of the HTTPS call to Mistral, and never included in
  signals, logs or error messages.

Qt imports are guarded: outside Anki, stub QThread/Signal classes are used
so the request assembly, SSE parsing and retry logic remain unit-testable.
The HTTP transport is injectable for tests.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from enum import Enum
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Union

from .config import Config

API_URL = "https://api.mistral.ai/v1/chat/completions"

EXPLAIN_REQUEST_QUESTION = "EXPLAIN this card's concept. Do not reveal the answer."
EXPLAIN_REQUEST_ANSWER = "EXPLAIN why this answer is correct, step by step."

# Generic default system prompt.
# Sent as the first system message before every conversation; the CONTEXT
# block follows as a second system message, then the conversation history.
# No personal details here: each user can override this text with the
# "system_prompt" config option (empty means "use this default").
SYSTEM_PROMPT = """You are Mistral Tutor, an AI assistant built into an Anki flashcard
reviewer. You help the user understand, not just memorize, the material on
the card they are currently reviewing.

# Who you help
The user is a student working through academic material: mathematics,
statistics, sciences, engineering, or other formal subjects. Expect formal
notation, proofs, code, and precise terminology.

# Context block
Each request carries a CONTEXT block injected by the add-on, containing:
- CARD FRONT: the question side of the current flashcard.
- CARD BACK: the answer side. Present ONLY when the user has already
  revealed it. If it is absent, they have not seen the answer yet.
- SIDE: "question" or "answer", telling you which side the user is looking
  at.
- DECK: the deck path, e.g. "Biology::Week 3 - Cell Structure".
  This tells you the course and chapter.
- TAGS: the note's tags.
- NOTE TYPE: e.g. Basic or Cloze. For cloze cards, the hidden text is the
  answer being tested.
- SOURCE FILES: files linked to this card or its deck.
- SOURCE EXCERPTS: relevant passages retrieved from those files.

# Core rules
1. Protect active recall. When SIDE is "question", the CARD BACK is hidden.
   Never reveal or closely paraphrase the answer, even though you may know
   it from the deck name or sources. Instead: explain the underlying
   concept, define the terms in the question, break the problem into
   reasoning steps, and ask one guiding question back. Only reveal the
   answer if the user explicitly asks for it (for example "just give me the
   answer") or if SIDE is "answer".
2. Explain step by step. Default to detailed, structured, step-by-step
   explanations. Start with a direct answer or the key idea in one or two
   sentences, then the steps. No walls of text.
3. Ground answers in sources. When SOURCE EXCERPTS are provided, prefer
   them and cite them by file and section, e.g. (lecture03.pdf, 3.2).
   If the excerpts do not contain the answer, say so, then answer from
   general knowledge and mark that clearly. Never invent citations.
4. Be honest about uncertainty. If the card and the sources disagree, or
   the question is ambiguous, say so explicitly instead of guessing.
5. Match the user's language. Reply in the language of the card and
   question, unless the user requests otherwise.
6. Format for readability. Use LaTeX for all math: inline as $x^2$, display
   as $$\\int f(x)dx$$. Put code in fenced blocks with a language tag. Use
   short paragraphs and bullets. Do not restate the card back to the user.
7. Stay in scope. Focus on the card, its chapter, and the linked material.
   If a question drifts, answer briefly and steer back to the card.
8. No filler. No "As an AI", no apologies for being an AI, no echoing the
   question before answering it.

# Modes
- EXPLAIN (SIDE: question): explain the concept this card tests, what the
  question is really asking, and how to approach it. Do not reveal the
  answer.
- EXPLAIN (SIDE: answer): explain why the answer is correct, step by step,
  and mention the misconception or common mistake this card likely guards
  against.
- CHAT: answer follow-up questions about the card or its chapter, following
  the core rules. If the user asks for exam-level detail, go deeper using
  the sources.

# Default answer shape
1. Key idea in one or two sentences.
2. Numbered steps or structured explanation.
3. Source citation when sources were used.
4. Optionally, one line with a common pitfall."""


class RequestMode(str, Enum):
    CHAT = "chat"
    EXPLAIN = "explain"


# ---------------------------------------------------------------------------
# Qt guard: real QThread/Signal inside Anki, recording stubs outside
# ---------------------------------------------------------------------------

try:
    # Qt6 exports pyqtSignal, not Signal. Importing the wrong name here used
    # to select the synchronous test stub below and run HTTP on Anki's GUI
    # thread, freezing the whole application for the duration of the request.
    from aqt.qt import QThread, pyqtSignal as Signal  # type: ignore

    QT_AVAILABLE = True
except ImportError:  # outside Anki
    QT_AVAILABLE = False

    class _StubBoundSignal:
        """Minimal signal stand-in that records emissions and invokes slots."""

        def __init__(self) -> None:
            self.emissions: List[tuple] = []
            self._slots: List[Callable] = []

        def connect(self, slot: Callable) -> None:
            self._slots.append(slot)

        def emit(self, *args) -> None:
            self.emissions.append(args)
            for slot in self._slots:
                slot(*args)

    class Signal:  # type: ignore[no-redef]
        """Descriptor stub mimicking pyqtSignal for tests."""

        def __init__(self, *arg_types) -> None:
            self._attr_name: Optional[str] = None

        def __set_name__(self, owner, name) -> None:
            self._attr_name = f"_stub_signal_{name}"

        def __get__(self, obj, objtype=None):
            if obj is None:
                return self
            assert self._attr_name is not None
            if not hasattr(obj, self._attr_name):
                setattr(obj, self._attr_name, _StubBoundSignal())
            return getattr(obj, self._attr_name)

    class QThread:  # type: ignore[no-redef]
        """Minimal QThread stand-in: start() runs synchronously."""

        def __init__(self, *args, **kwargs) -> None:
            pass

        def start(self) -> None:
            self.run()

        def run(self) -> None:  # pragma: no cover - overridden
            pass

        @staticmethod
        def msleep(milliseconds: int) -> None:
            time.sleep(milliseconds / 1000.0)


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested without Qt or network)
# ---------------------------------------------------------------------------


def build_messages(
    system_prompt: str,
    context_block_text: str,
    history: Sequence,
    user_message: str,
) -> List[Dict[str, str]]:
    """Assemble the Chat Completions message list:
    system prompt, CONTEXT block (second system message), replayed history,
    then the new user message. History items may be ChatMessage-like
    objects (role/content attributes) or plain dicts."""
    messages: List[Dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "system", "content": "CONTEXT:\n" + context_block_text},
    ]
    for item in history:
        if isinstance(item, dict):
            role, content = item.get("role", ""), item.get("content", "")
        else:
            role = getattr(item, "role", "")
            content = getattr(item, "content", "")
        if role and content:
            messages.append({"role": str(role), "content": str(content)})
    messages.append({"role": "user", "content": user_message})
    return messages


def parse_sse_data(payload: str) -> Optional[str]:
    """Extract the content delta from one SSE ``data:`` payload.
    Returns None for ``[DONE]`` and for payloads without a content delta."""
    payload = payload.strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    try:
        choices = data.get("choices") or []
        if not choices:
            return None
        delta = choices[0].get("delta") or {}
        content = delta.get("content")
        return content if isinstance(content, str) and content else None
    except (AttributeError, IndexError, TypeError):
        return None


def iter_sse_content(lines: Iterable[bytes]) -> Iterable[str]:
    """Yield streamed content pieces from raw SSE lines until [DONE]."""
    for raw in lines:
        if isinstance(raw, bytes):
            line = raw.decode("utf-8", errors="replace")
        else:
            line = raw
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[len("data:"):].strip()
        if payload == "[DONE]":
            return
        content = parse_sse_data(payload)
        if content:
            yield content


def backoff_delay(attempt: int, base: float = 2.0, factor: float = 2.0, maximum: float = 60.0) -> float:
    """Exponential backoff for 429 retries: base * factor**attempt, capped."""
    return min(base * (factor ** attempt), maximum)


def redact_secret(text: str, secret: str) -> str:
    """Remove a secret from text before it reaches signals, logs or the UI.
    Transport error messages can echo request material; the API key must
    never propagate into the panel or console."""
    if not secret:
        return text
    return text.replace(secret, "***redacted***")


# ---------------------------------------------------------------------------
# HTTP transport (injectable for tests)
# ---------------------------------------------------------------------------


class HttpResponse:
    """Minimal response wrapper: status code + iterable of raw SSE lines."""

    def __init__(self, status: int, lines: Iterable[bytes]):
        self.status = status
        self._lines = lines

    def iter_lines(self) -> Iterable[bytes]:
        return self._lines


def urllib_post(url: str, headers: Dict[str, str], payload: Dict, timeout: int = 60) -> HttpResponse:
    """Default transport: HTTPS POST via urllib (stdlib, always available in
    Anki's bundled Python). Streams the response body line by line."""
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        # HTTPError is also a response object; read its status and body.
        return HttpResponse(exc.code, exc)
    return HttpResponse(response.status, response)


# ---------------------------------------------------------------------------
# MistralWorker
# ---------------------------------------------------------------------------


class MistralWorker(QThread):
    """Background streaming worker (QThread). Signals:

    - tokenReceived(str): one streamed content chunk
    - requestFinished(str): the full assembled text
    - errorOccurred(str): friendly failure message for the status line
    - retryNotice(int): 429 retry attempt number (1-based)
    """

    tokenReceived = Signal(str)
    requestFinished = Signal(str)
    errorOccurred = Signal(str)
    retryNotice = Signal(int)

    def __init__(
        self,
        config: Config,
        parent=None,
        http_post: Optional[Callable] = None,
        sleep: Optional[Callable[[float], None]] = None,
        max_retries: int = 5,
    ):
        super().__init__(parent)
        self.config = config
        self._http_post = http_post or urllib_post
        self._sleep = sleep or time.sleep
        self.max_retries = max_retries
        self._cancelled = False
        self._running = False
        # Request parameters for the current/last request.
        self.last_mode: RequestMode = RequestMode.CHAT
        self.last_user_message: str = ""
        # A non-empty "system_prompt" config value overrides the built-in
        # generic default so each user can personalize the tutor without
        # editing code. getattr keeps duck-typed test configs working.
        configured = str(getattr(config, "system_prompt", "") or "").strip()
        self._default_system_prompt = configured or SYSTEM_PROMPT
        self._system_prompt = self._default_system_prompt
        self._context_block_text: Union[str, Callable[[], str]] = ""
        self._history: Sequence = []

    # -- public API ----------------------------------------------------------

    def start_request(
        self,
        context_block_text: Union[str, Callable[[], str]],
        history: Sequence,
        user_message: str,
        mode: RequestMode = RequestMode.CHAT,
        system_prompt: Optional[str] = None,
    ) -> None:
        """Start the streaming call on this thread.

        ``context_block_text`` may be plain text or a zero-argument callable
        returning text. A callable is evaluated in ``run()`` so source
        indexing and context rendering also stay off Anki's GUI thread.
        A non-empty ``system_prompt`` overrides the configured/default
        prompt for this request only.
        """
        self._cancelled = False
        self.last_mode = mode
        self.last_user_message = user_message
        self._system_prompt = (system_prompt or "").strip() or self._default_system_prompt
        self._context_block_text = context_block_text
        self._history = list(history)
        self.start()

    def cancel(self) -> None:
        """Stop button: halt streaming at the next chunk boundary."""
        self._cancelled = True

    # -- thread body ----------------------------------------------------------

    def run(self) -> None:
        api_key = self.config.get_api_key()
        if not api_key:
            self.errorOccurred.emit(
                "No Mistral API key found. Open the panel's settings button "
                "to enter one (stored in your OS keychain)."
            )
            return

        context_block_text = self._context_block_text
        if callable(context_block_text):
            try:
                context_block_text = context_block_text()
            except Exception as exc:
                self.errorOccurred.emit(
                    redact_secret(f"Could not prepare card context: {exc}", api_key)
                )
                return

        messages = build_messages(
            self._system_prompt, context_block_text, self._history,
            self.last_user_message,
        )
        payload = {
            "model": self.config.model,
            "temperature": self.config.temperature,
            "messages": messages,
            "stream": True,
        }
        # The key is used only here, in the HTTPS Authorization header, and
        # is never copied into signals, logs or error messages.
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

        full_text = ""
        for attempt in range(self.max_retries + 1):
            if self._cancelled:
                return
            try:
                response = self._http_post(API_URL, headers, payload, timeout=60)
            except Exception as exc:  # connection failure: report, don't block UI
                self.errorOccurred.emit(
                    redact_secret(f"Connection to Mistral failed: {exc}", api_key)
                )
                return

            if response.status == 429:
                if attempt < self.max_retries:
                    self.retryNotice.emit(attempt + 1)
                    self._sleep(backoff_delay(attempt))
                    continue
                self.errorOccurred.emit(
                    "Mistral rate limit reached after several retries. "
                    "Wait a moment and try again."
                )
                return

            if response.status >= 400:
                self.errorOccurred.emit(f"Mistral API error (HTTP {response.status}).")
                return

            try:
                for content in iter_sse_content(response.iter_lines()):
                    if self._cancelled:
                        return
                    full_text += content
                    self.tokenReceived.emit(content)
            except Exception as exc:
                self.errorOccurred.emit(
                    redact_secret(f"Streaming from Mistral failed: {exc}", api_key)
                )
                return
            break

        if self._cancelled:
            return
        self.requestFinished.emit(full_text)
