"""Side panel: QDockWidget hosting the chat webview UI (design doc
section 2.1 / R1-R3).

The panel contains only the chat UI; the Explain button lives on the Anki
toolbar and routes through the add-on entry point (R3). JavaScript reaches
Python through the standard ``pycmd`` bridge; Python pushes streamed tokens
into the page with ``webview.eval()``.

Qt/Anki imports are guarded so this module imports outside Anki; the pure
helpers (``js_str``, ``parse_pycmd``) are unit-tested there.
"""

from __future__ import annotations

import json
import os
from typing import Callable, List, Optional, Tuple

from .storage import ChatHistoryStorage, ChatMessage, ExplainStorage, StoredExplanation

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def js_str(value: str) -> str:
    """Encode a Python string as a JS string literal for webview.eval().
    json.dumps produces a valid, safely-escaped JS string; "</" is additionally
    escaped as "<\\/" so the value cannot break out of a <script> block."""
    return json.dumps(value).replace("</", "<\\/")


def parse_pycmd(command: str) -> Tuple[str, str]:
    """Parse a pycmd bridge command into (action, argument).

    Supported actions: "send" (arg = user text), "clear", "regenerate",
    "stop", "settings". Unknown commands yield ("unknown", original command).
    """
    command = (command or "").strip()
    if command.startswith("send:"):
        return "send", command[len("send:"):]
    if command in ("clear", "regenerate", "stop", "settings"):
        return command, ""
    return "unknown", command


try:
    from aqt.qt import QDockWidget, Qt
    from aqt.webview import AnkiWebView

    QT_AVAILABLE = True
except ImportError:  # pragma: no cover - outside Anki
    QT_AVAILABLE = False


if QT_AVAILABLE:

    class SidePanel(QDockWidget):
        """Docked chat panel attached to Anki's main window."""

        def __init__(
            self,
            mw,
            history_storage: ChatHistoryStorage,
            explain_storage: ExplainStorage,
            on_user_message: Callable[[str], None],
            on_regenerate: Callable[[], None],
            on_stop: Callable[[], None],
            on_settings: Optional[Callable[[], None]] = None,
        ):
            super().__init__("Mistral Tutor", mw)
            self.mw = mw
            self.history_storage = history_storage
            self.explain_storage = explain_storage
            self._on_user_message = on_user_message
            self._on_regenerate = on_regenerate
            self._on_stop = on_stop
            self._on_settings = on_settings
            self.current_card_id: Optional[int] = None
            self.current_side: str = "question"

            self.setObjectName("MistralTutorSidePanel")
            self.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)

            self.web = AnkiWebView(title="Mistral Tutor")
            self.setWidget(self.web)
            self.web.set_bridge_command(self._on_bridge_command, self)
            self.web.stdHtml(self._load_html(), context=self)

            self.mw.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self)
            self.hide()

        # -- HTML ------------------------------------------------------------

        def _load_html(self) -> str:
            """Read web/panel.html and inline web/panel.js into it (avoids
            relative-path issues inside the Anki webview)."""
            with open(os.path.join(WEB_DIR, "panel.html"), "r", encoding="utf-8") as handle:
                html = handle.read()
            with open(os.path.join(WEB_DIR, "panel.js"), "r", encoding="utf-8") as handle:
                js = handle.read()
            return html.replace("/* INLINE_PANEL_JS */", js)

        # -- public API (class diagram) ---------------------------------------

        def toggle(self) -> None:
            self.setVisible(not self.isVisible())

        def set_idle(self) -> None:
            """Panel goes idle outside review mode."""
            self.current_card_id = None
            self._eval(f"setIdle()")

        def load_conversation(self, card_id: int, side: str = "question") -> None:
            """Restore the stored per-card conversation (collapsed at the
            top) and any stored explanation for this card and side (R1/R3)."""
            self.current_card_id = card_id
            self.current_side = side
            messages = self.history_storage.load(card_id, max_turns=10**9)
            explanation = self.explain_storage.get(card_id, side)
            self._eval(
                "loadConversation({messages}, {explanation})".format(
                    messages=js_str(json.dumps([
                        {"role": m.role, "content": m.content} for m in messages
                    ])),
                    explanation=js_str(json.dumps(
                        {"side": explanation.side, "text": explanation.text}
                        if explanation else None
                    )),
                )
            )

        def append_user_message(self, text: str) -> None:
            self._eval(f"appendMessage('user', {js_str(text)})")

        def append_token(self, text: str) -> None:
            """Push one streamed token into the page."""
            self._eval(f"renderToken({js_str(text)})")

        def set_status(self, text: str) -> None:
            self._eval(f"setStatus({js_str(text)})")

        def show_explanation(self, side: str, text: str) -> None:
            """Display a stored or freshly generated explanation, with the
            Regenerate control next to it (R3)."""
            self._eval(f"showExplanation({js_str(side)}, {js_str(text)})")

        def clear_chat(self) -> None:
            self._eval("clearChat()")

        def begin_assistant_message(self) -> None:
            self._eval("beginAssistantMessage()")

        def finish_streaming(self) -> None:
            self._eval("finishStreaming()")

        def begin_explanation_stream(self, side: str) -> None:
            """Start streaming a fresh explanation into the explanation box."""
            self._eval(f"beginExplanationStream({js_str(side)})")

        def append_explanation_token(self, text: str) -> None:
            self._eval(f"renderExplanationToken({js_str(text)})")

        # -- pycmd bridge ------------------------------------------------------

        def _on_bridge_command(self, cmd: str) -> None:
            self.on_pycmd(cmd)

        def on_pycmd(self, command: str) -> None:
            """Entry point for messages arriving over the pycmd bridge."""
            action, arg = parse_pycmd(command)
            if action == "send":
                text = arg.strip()
                if text:
                    self._on_user_message(text)
            elif action == "clear":
                # Clear only clears the chat; never stored explanations (R3).
                if self.current_card_id is not None:
                    self.history_storage.clear(self.current_card_id)
                self.clear_chat()
            elif action == "regenerate":
                self._on_regenerate()
            elif action == "stop":
                self._on_stop()
            elif action == "settings":
                # Settings button in the panel header: reaches the settings
                # dialog even when Anki's menu API differs between versions.
                if self._on_settings is not None:
                    self._on_settings()

        # -- helpers -----------------------------------------------------------

        def _eval(self, script: str) -> None:
            self.web.eval(script)

else:

    class SidePanel:  # type: ignore[no-redef]
        """Placeholder when Qt is unavailable (outside Anki)."""

        def __init__(self, *args, **kwargs):
            raise RuntimeError("SidePanel requires the Anki runtime (aqt)")
