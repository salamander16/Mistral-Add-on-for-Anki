"""Side panel: QDockWidget hosting the chat webview UI (design doc
section 2.1 / R1-R3).

The panel contains only the chat UI; the Explain button lives on the Anki
toolbar and routes through the add-on entry point (R3). JavaScript reaches
Python through the standard ``pycmd`` bridge; Python pushes streamed tokens
into the page with ``webview.eval()``.

The panel is never hidden: "closed" means dragged/resized to zero width,
where only the main window's dotted separator handle remains visible at
the edge of the screen. The user can drag freely from zero back up to any
width; the toggle shortcut closes to zero and reopens to the remembered
width, and Explain reopens a closed panel.

Qt/Anki imports are guarded so this module imports outside Anki; the pure
helpers (``js_str``, ``parse_pycmd``, ``PanelState``) are unit-tested there.
"""

from __future__ import annotations

import json
import os
from typing import Callable, List, Optional, Tuple

from .storage import ChatHistoryStorage, ChatMessage, ExplainStorage, StoredExplanation

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
MATHJAX_PATH = os.path.join(WEB_DIR, "vendor", "mathjax", "tex-chtml-full.js")


def load_panel_html() -> str:
    """Build the panel page: panel.html with panel.js and the vendored
    MathJax bundle inlined into it.

    Inlining (rather than script src) avoids relative-path issues inside
    the Anki webview and lets math render offline, exactly like Anki's
    own reviewer — the bundle is the same file Anki ships for cards.
    """
    with open(os.path.join(WEB_DIR, "panel.html"), "r", encoding="utf-8") as handle:
        html = handle.read()
    with open(os.path.join(WEB_DIR, "panel.js"), "r", encoding="utf-8") as handle:
        js = handle.read()
    with open(MATHJAX_PATH, "r", encoding="utf-8") as handle:
        mathjax = handle.read()
    return html.replace("/* INLINE_MATHJAX */", mathjax).replace(
        "/* INLINE_PANEL_JS */", js
    )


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


# ---------------------------------------------------------------------------
# Panel open/closed state (pure logic, unit-tested without Qt)
# ---------------------------------------------------------------------------

CLOSED_WIDTH = 1
"""Width of the closed panel, in pixels.

``QMainWindow.resizeDocks`` refuses 0 ("all sizes need to be larger than
0"), so closed is 1px — visually zero: only the window's dotted separator
handle remains visible at the edge of the screen, and it stays grabbable.
"""

CLOSED_MAX_WIDTH = 24
"""Widths at or below this count as closed.

Dragging the separator to the edge does not reach 0 — it bottoms out at
a few pixels (the separator handle itself, ~8px measured offscreen), so
the closed test must sit above that sliver. 24px is still visually just
the dotted handle at the edge of the screen.
"""

MIN_EXPANDED_WIDTH = 200
"""Widths below this are treated as accidental drags, not remembered."""

DEFAULT_PANEL_WIDTH = 420
"""Width used when reopening before any user-sized width is known."""


class PanelState:
    """Remembers the panel width to restore when reopening from zero.

    Open/closed is decided from the dock's ACTUAL width (see
    ``SidePanel._current_width``), never from a cached flag: a flag synced
    from resize events can go stale when layout events arrive out of
    order, which made Explain fail to reopen a closed panel.
    """

    def __init__(self) -> None:
        self._width = DEFAULT_PANEL_WIDTH

    def remember(self, current_width: Optional[int]) -> None:
        """Remember a sane width to restore on reopen.

        Widths below ``MIN_EXPANDED_WIDTH`` are ignored (accidental drag);
        the previously remembered width is kept.
        """
        if current_width is not None and current_width >= MIN_EXPANDED_WIDTH:
            self._width = current_width

    def target_width(self) -> int:
        """Width to restore when reopening the panel."""
        return self._width


def is_closed(width: int, visible: bool = True) -> bool:
    """Decide from actual geometry whether the panel counts as closed.

    Closed means: hidden, or at/below ``CLOSED_MAX_WIDTH`` (the sliver
    that remains when the user drags the separator to the edge — only
    the dotted handle shows). Decisions use this instead of a cached
    flag, which could go stale when layout events arrive out of order.
    """
    return not visible or width <= CLOSED_MAX_WIDTH


try:
    from aqt.qt import QApplication, QDockWidget, QEvent, QTimer, QWidget, Qt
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
            self._state = PanelState()

            self.setObjectName("MistralTutorSidePanel")
            self.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
            # No native title bar: the web UI has its own header, and without
            # a title bar there is no X button that could hide the panel
            # completely — "closed" only ever means zero width.
            self.setTitleBarWidget(QWidget(self))
            # Free dragging: pull the edge all the way to zero (only the
            # dotted separator handle remains) and back up to any width.
            self.setMinimumWidth(0)

            self.web = AnkiWebView(title="Mistral Tutor")
            self.setWidget(self.web)
            self.web.set_bridge_command(self._on_bridge_command, self)
            self.web.stdHtml(load_panel_html(), context=self)

            self.mw.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self)
            # Start closed (zero width): only the dotted handle is visible.
            # Try immediately, and again once the main window is shown —
            # resizeDocks needs a visible window to take effect reliably.
            self._apply_width(CLOSED_WIDTH)
            QTimer.singleShot(0, lambda: self._apply_width(CLOSED_WIDTH))

        # -- public API (class diagram) ---------------------------------------

        def _flush_layout(self) -> None:
            """Apply pending layout so width()/visibility reads are current.

            ``resizeDocks`` and ``setVisible`` apply through the event loop,
            so plain reads can be stale; flushing LayoutRequest events makes
            them reflect the latest requested state.
            """
            QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)

        def _current_width(self) -> int:
            """Actual dock width, with pending layout flushed first."""
            self._flush_layout()
            return self.width()

        def is_expanded(self) -> bool:
            """True when the panel is visibly open; False = closed sliver."""
            return not is_closed(self._current_width(), self.isVisible())

        def toggle(self) -> None:
            """Close to the sliver or reopen — the panel is never hidden."""
            if self.is_expanded():
                self._state.remember(self._current_width())
                self._apply_width(CLOSED_WIDTH)
            else:
                self._apply_width(self._state.target_width())

        def expand(self) -> None:
            """Reopen to the remembered width (Explain, toggle shortcut)."""
            if self.is_expanded():
                return
            self._apply_width(self._state.target_width())

        def collapse(self) -> None:
            """Close to the sliver, remembering the current width."""
            if not self.is_expanded():
                return
            self._state.remember(self._current_width())
            self._apply_width(CLOSED_WIDTH)

        def _apply_width(self, width: int) -> None:
            """Show and resize the dock (closed means sliver, not hidden).

            The flush between showing and resizing matters when the dock
            was hidden: the layout must register it as visible before
            resizeDocks will size it.
            """
            self.setVisible(True)
            self._flush_layout()
            self.mw.resizeDocks([self], [width], Qt.Orientation.Horizontal)
            self._flush_layout()

        def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
            """Remember sane widths from manual drags.

            Open/closed decisions always use the actual width (see
            _current_width), so this only feeds the remembered width —
            remember() itself ignores sub-MIN_EXPANDED_WIDTH sizes, which
            keeps closes and tiny drags from being stored.
            """
            super().resizeEvent(event)
            if getattr(self, "_state", None) is not None:
                self._state.remember(event.size().width())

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
