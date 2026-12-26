"""Side panel: QDockWidget hosting the chat webview UI (design doc
section 2.1 / R1-R3).

The panel contains only the chat UI; the Explain button lives on the Anki
toolbar and routes through the add-on entry point (R3). JavaScript reaches
Python through the standard ``pycmd`` bridge; Python pushes streamed tokens
into the page with ``webview.eval()``.

The panel is never fully hidden: "closed" means collapsed to a thin edge
strip (``_PanelStrip``) that stays visible at the side of the window.
Clicking the strip, the toggle shortcut, or Explain expands it again.
Dragging the panel's edge below a threshold snaps it to the strip, and
dragging the strip back out snaps it open (``snap_action``).

Qt/Anki imports are guarded so this module imports outside Anki; the pure
helpers (``js_str``, ``parse_pycmd``, ``PanelState``) are unit-tested there.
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


# ---------------------------------------------------------------------------
# Panel open/closed state (pure logic, unit-tested without Qt)
# ---------------------------------------------------------------------------

STRIP_WIDTH = 28
"""Width of the collapsed edge strip, in pixels."""

MIN_EXPANDED_WIDTH = 200
"""Widths below this are treated as accidental drags, not remembered."""

DEFAULT_PANEL_WIDTH = 420
"""Width used when expanding before any user-sized width is known."""


class PanelState:
    """Expanded/collapsed state of the side panel.

    The panel is never fully hidden: "closed" means collapsed to a thin
    edge strip that stays visible at the side of the window. This class
    tracks the state and the width to restore when expanding again.
    """

    def __init__(self) -> None:
        self._expanded = False
        self._expanded_width = DEFAULT_PANEL_WIDTH

    def is_expanded(self) -> bool:
        return self._expanded

    def expand(self) -> None:
        self._expanded = True

    def collapse(self, current_width: Optional[int] = None) -> None:
        """Collapse, remembering a sane width to restore on expand.

        Widths below ``MIN_EXPANDED_WIDTH`` are ignored (accidental drag);
        the previously remembered width is kept.
        """
        if current_width is not None and current_width >= MIN_EXPANDED_WIDTH:
            self._expanded_width = current_width
        self._expanded = False

    def toggle(self, current_width: Optional[int] = None) -> bool:
        """Flip between expanded and collapsed; returns the new state."""
        if self._expanded:
            self.collapse(current_width)
        else:
            self.expand()
        return self._expanded

    def target_width(self) -> int:
        """Dock width for the current state."""
        return self._expanded_width if self._expanded else STRIP_WIDTH


SNAP_COLLAPSE_WIDTH = 100
"""Drag the expanded panel below this width and it snaps to the strip."""

SNAP_EXPAND_WIDTH = 60
"""Drag the collapsed strip beyond this width and it snaps open again."""


def snap_action(expanded: bool, width: int) -> Optional[str]:
    """Decide what a drag-resize to ``width`` should do.

    Returns ``"collapse"``, ``"expand"``, or None (keep the current state).
    The two thresholds differ (hysteresis) so the panel cannot oscillate:
    a collapsed panel rests at ``STRIP_WIDTH`` and an expanded one never
    rests below ``SNAP_COLLAPSE_WIDTH``.
    """
    if expanded and width < SNAP_COLLAPSE_WIDTH:
        return "collapse"
    if not expanded and width > SNAP_EXPAND_WIDTH:
        return "expand"
    return None


try:
    from aqt.qt import (
        QDockWidget,
        QFrame,
        QLabel,
        QPalette,
        QStackedWidget,
        QTimer,
        QVBoxLayout,
        QWidget,
        QWIDGETSIZE_MAX,
        Qt,
    )
    from aqt.webview import AnkiWebView

    QT_AVAILABLE = True
except ImportError:  # pragma: no cover - outside Anki
    QT_AVAILABLE = False


if QT_AVAILABLE:

    class _PanelStrip(QFrame):
        """Thin edge strip shown while the panel is collapsed.

        This is the panel's "closed" state: a narrow, always-visible strip
        at the side of the window. Clicking it expands the panel again.
        """

        def __init__(self, on_click: Callable[[], None], parent=None) -> None:
            super().__init__(parent)
            self._on_click = on_click
            self._base_palette = QPalette(self.palette())
            self.setObjectName("MistralTutorStrip")
            self.setMinimumWidth(STRIP_WIDTH)  # stretches while dragging out
            self.setFrameShape(QFrame.Shape.NoFrame)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(
                "Mistral Tutor — click or drag to open (or Ctrl+Shift+M)"
            )

            layout = QVBoxLayout(self)
            layout.setContentsMargins(0, 8, 0, 8)
            layout.setSpacing(6)
            arrow = QLabel("\u27e8")  # ⟨ points towards the panel content
            arrow.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            layout.addWidget(arrow)
            # Vertical title: one character per line.
            title = QLabel("\n".join("Mistral Tutor"))
            title.setAlignment(
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
            )
            layout.addWidget(title)
            layout.addStretch(1)

        def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt API
            if event.button() == Qt.MouseButton.LeftButton:
                self._on_click()
            super().mousePressEvent(event)

        def enterEvent(self, event) -> None:  # noqa: N802 - Qt API
            palette = QPalette(self._base_palette)
            palette.setColor(
                QPalette.ColorRole.Window,
                palette.color(QPalette.ColorRole.Highlight),
            )
            self.setPalette(palette)
            self.setAutoFillBackground(True)
            super().enterEvent(event)

        def leaveEvent(self, event) -> None:  # noqa: N802 - Qt API
            self.setPalette(self._base_palette)
            self.setAutoFillBackground(False)
            super().leaveEvent(event)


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
            self._applying = False
            # Drag-resizes are debounced: the snap happens once the drag
            # settles, so it never fights the splitter mid-drag.
            self._snap_timer = QTimer(self)
            self._snap_timer.setSingleShot(True)
            self._snap_timer.setInterval(150)
            self._snap_timer.timeout.connect(self._maybe_snap)

            self.setObjectName("MistralTutorSidePanel")
            self.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
            # No native title bar: the web UI has its own header, and without
            # a title bar there is no X button that could hide the panel
            # completely — "closed" only ever means collapsed to the strip.
            self.setTitleBarWidget(QWidget(self))

            self.web = AnkiWebView(title="Mistral Tutor")
            self._strip = _PanelStrip(on_click=self.expand, parent=self)
            self._stack = QStackedWidget(self)
            self._stack.addWidget(self.web)
            self._stack.addWidget(self._strip)
            self.setWidget(self._stack)
            self.web.set_bridge_command(self._on_bridge_command, self)
            self.web.stdHtml(self._load_html(), context=self)

            self.mw.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self)
            # Start collapsed: only the edge strip is visible. The geometry
            # is applied once the main window is shown (resizeDocks needs a
            # visible window to take effect reliably).
            self._stack.setCurrentWidget(self._strip)
            self.setMinimumWidth(STRIP_WIDTH)
            self.setMaximumWidth(STRIP_WIDTH)
            QTimer.singleShot(0, self._apply_state)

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

        def is_expanded(self) -> bool:
            """True when the full panel is shown; False = collapsed to strip."""
            return self._state.is_expanded()

        def toggle(self) -> None:
            """Collapse to the edge strip or expand back — never fully hidden."""
            self._state.toggle(self.width())
            self._apply_state()

        def expand(self) -> None:
            """Show the full panel (strip click, Explain, toggle shortcut)."""
            if self._state.is_expanded():
                return
            self._state.expand()
            self._apply_state()

        def collapse(self) -> None:
            """Reduce the panel to the thin edge strip; it stays visible."""
            if not self._state.is_expanded():
                return
            self._state.collapse(self.width())
            self._apply_state()

        def _apply_state(self) -> None:
            """Sync dock content and geometry with the current PanelState."""
            self._applying = True
            try:
                expanded = self._state.is_expanded()
                self._stack.setCurrentWidget(self.web if expanded else self._strip)
                # Constraints stay permissive in both states so the user can
                # drag the edge; resizeEvent snaps a drag past the thresholds
                # into a collapse/expand (see snap_action).
                self.setMinimumWidth(STRIP_WIDTH)
                self.setMaximumWidth(QWIDGETSIZE_MAX)
                self.setVisible(True)  # the panel is never fully hidden
                self.mw.resizeDocks(
                    [self], [self._state.target_width()], Qt.Orientation.Horizontal
                )
            finally:
                self._applying = False

        def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
            """Restart the debounce timer on every drag-resize."""
            super().resizeEvent(event)
            if getattr(self, "_snap_timer", None) is None or self._applying:
                return
            self._snap_timer.start()

        def _maybe_snap(self) -> None:
            """Apply snap_action once a drag-resize has settled."""
            if self._applying:
                return
            action = snap_action(self._state.is_expanded(), self.width())
            if action == "collapse":
                self.collapse()
            elif action == "expand":
                self.expand()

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
