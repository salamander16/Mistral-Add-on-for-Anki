"""Tests for the Qt SidePanel, run against the fake aqt/Qt stubs in qt_stubs.py.

The real ``mistral_tutor.panel`` only defines ``SidePanel`` when Qt is
importable (inside Anki). Here we load a fresh copy of panel.py bound to the
fake Qt modules so the dock/widget logic is exercised outside Anki. The real
module is never mutated (see qt_stubs.load_with_fake_qt).
"""

import json

import pytest

import qt_stubs
from qt_stubs import FakeMainWindow, FakeQTimer, FakeQApplication

from mistral_tutor.storage import ChatHistoryStorage, ChatMessage


@pytest.fixture(scope="module")
def panel_qt():
    """A fresh panel module whose SidePanel is the real Qt class on fake Qt."""
    return qt_stubs.load_with_fake_qt("panel.py", "mistral_tutor._panel_qt_test")


@pytest.fixture
def mw():
    return FakeMainWindow()


@pytest.fixture
def make_panel(panel_qt, mw, db_path):
    """Build a SidePanel with recording callbacks; returns (panel, calls)."""
    def factory(history_storage=None):
        calls = []
        storage = history_storage or ChatHistoryStorage(db_path)
        panel = panel_qt.SidePanel(
            mw,
            history_storage=storage,
            on_user_message=lambda text: calls.append(("user_message", text)),
            on_regenerate=lambda: calls.append(("regenerate",)),
            on_stop=lambda: calls.append(("stop",)),
            on_settings=lambda: calls.append(("settings",)),
        )
        return panel, calls, storage

    return factory


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_panel_starts_closed_at_sliver_width(panel_qt, make_panel, mw):
    panel, calls, _ = make_panel()
    assert panel_qt.QT_AVAILABLE is True
    # Docked on the right, no native title bar, free dragging from zero.
    assert mw.dock_widgets == [("RightDockWidgetArea", panel)]
    assert panel._title_bar is not None
    assert panel._minimum_width == 0
    assert panel._object_name == "MistralTutorSidePanel"
    # Starts closed: 1px sliver, but visible (never hidden).
    assert panel.width() == panel_qt.CLOSED_WIDTH
    assert panel.isVisible() is True
    assert panel.is_expanded() is False
    # Webview received the assembled HTML and the bridge handler.
    assert panel.web.std_html is not None
    assert panel.web.bridge_handler is not None
    # A deferred re-close is scheduled for when the window is shown.
    assert any(delay == 0 for delay, _ in FakeQTimer.scheduled)


def test_panel_eval_scripts_reach_webview(make_panel):
    panel, _, _ = make_panel()
    panel.web.evaled.clear()
    panel.set_status("hello")
    panel.append_token("tok")
    assert panel.web.evaled == [
        'setStatus("hello")',
        'renderToken("tok")',
    ]


# ---------------------------------------------------------------------------
# Open / closed / toggle / expand / collapse
# ---------------------------------------------------------------------------


def test_toggle_collapses_then_reopens_to_remembered_width(make_panel):
    panel, _, _ = make_panel()
    panel.setWidth(500)
    panel.setVisible(True)

    panel.toggle()  # expanded -> collapse to sliver, remembering 500
    assert panel.width() == 1
    assert panel.is_expanded() is False

    panel.toggle()  # closed -> reopen to remembered width
    assert panel.width() == 500
    assert panel.is_expanded() is True


def test_expand_reopens_closed_panel_but_not_already_open(make_panel):
    panel, _, _ = make_panel()
    assert panel.is_expanded() is False
    panel.expand()
    assert panel.is_expanded() is True
    width = panel.width()
    panel.expand()  # no-op when already open
    assert panel.width() == width


def test_collapse_remembers_width_and_closes(make_panel):
    panel, _, _ = make_panel()
    panel.setWidth(640)
    panel.setVisible(True)
    panel.collapse()
    assert panel.width() == 1
    assert panel._state.target_width() == 640
    panel.collapse()  # no-op when already closed
    assert panel.width() == 1


def test_apply_width_shows_and_resizes(make_panel, mw):
    panel, _, _ = make_panel()
    mw.resize_calls.clear()
    panel._apply_width(300)
    assert panel.isVisible() is True
    assert panel.width() == 300
    assert mw.resize_calls[-1][1] == [300]
    # Layout is flushed around the resize so width reads are current.
    assert FakeQApplication.posted_events  # sendPostedEvents was called


def test_resize_event_remembers_sane_width_only(make_panel):
    panel, _, _ = make_panel()

    class FakeSize:
        def __init__(self, w):
            self._w = w

        def width(self):
            return self._w

    class FakeEvent:
        def __init__(self, w):
            self._size = FakeSize(w)

        def size(self):
            return self._size

    panel.resizeEvent(FakeEvent(700))
    assert panel._state.target_width() == 700
    panel.resizeEvent(FakeEvent(10))  # accidental narrow drag ignored
    assert panel._state.target_width() == 700


# ---------------------------------------------------------------------------
# Conversation / streaming rendering
# ---------------------------------------------------------------------------


def test_load_conversation_renders_stored_messages(make_panel, db_path):
    storage = ChatHistoryStorage(db_path)
    storage.append(42, ChatMessage("user", "hi"))
    storage.append(42, ChatMessage("assistant", "hello"))
    panel, _, _ = make_panel(history_storage=storage)
    panel.web.evaled.clear()

    panel.load_conversation(42, "answer")

    assert panel.current_card_id == 42
    assert panel.current_side == "answer"
    script = panel.web.evaled[-1]
    assert script.startswith("loadConversation(")
    payload = json.loads(script[len("loadConversation("):-1])
    assert json.loads(payload) == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]


def test_set_idle_clears_card_and_evals(make_panel):
    panel, _, _ = make_panel()
    panel.current_card_id = 7
    panel.web.evaled.clear()
    panel.set_idle()
    assert panel.current_card_id is None
    assert panel.web.evaled == ["setIdle()"]


def test_streaming_and_explanation_helpers(make_panel):
    panel, _, _ = make_panel()
    panel.web.evaled.clear()
    panel.append_user_message("question text")
    panel.begin_assistant_message()
    panel.finish_streaming()
    panel.clear_chat()
    panel.show_explanation("question", "stored text")
    panel.begin_explanation_stream("answer")
    panel.append_explanation_token("chunk")
    joined = "\n".join(panel.web.evaled)
    assert "appendMessage('user'" in joined
    assert "beginAssistantMessage()" in joined
    assert "finishStreaming()" in joined
    assert "clearChat()" in joined
    assert "showExplanation(" in joined and "stored text" in joined
    assert "beginExplanationStream(" in joined
    assert "renderExplanationToken(" in joined


# ---------------------------------------------------------------------------
# pycmd bridge
# ---------------------------------------------------------------------------


def test_on_pycmd_send_calls_user_message_when_non_empty(make_panel):
    panel, calls, _ = make_panel()
    panel.on_pycmd("send:  what is backprop?  ")
    panel.on_pycmd("send:   ")  # blank: ignored
    assert calls == [("user_message", "what is backprop?")]


def test_on_pycmd_clear_clears_history_and_chat(make_panel, db_path):
    storage = ChatHistoryStorage(db_path)
    storage.append(5, ChatMessage("user", "x"))
    panel, _, _ = make_panel(history_storage=storage)
    panel.current_card_id = 5
    panel.web.evaled.clear()

    panel.on_pycmd("clear")

    assert storage.load(5, 6) == []
    assert "clearChat()" in panel.web.evaled


def test_on_pycmd_clear_without_card_still_clears_chat(make_panel):
    panel, _, _ = make_panel()
    panel.current_card_id = None
    panel.web.evaled.clear()
    panel.on_pycmd("clear")  # must not raise
    assert "clearChat()" in panel.web.evaled


def test_on_pycmd_regenerate_stop_settings(make_panel):
    panel, calls, _ = make_panel()
    panel.on_pycmd("regenerate")
    panel.on_pycmd("stop")
    panel.on_pycmd("settings")
    assert calls == [("regenerate",), ("stop",), ("settings",)]


def test_on_pycmd_settings_without_handler_is_safe(panel_qt, mw, db_path):
    panel = panel_qt.SidePanel(
        mw,
        history_storage=ChatHistoryStorage(db_path),
        on_user_message=lambda t: None,
        on_regenerate=lambda: None,
        on_stop=lambda: None,
        on_settings=None,
    )
    panel.on_pycmd("settings")  # no handler: must not raise


def test_on_pycmd_unknown_is_ignored(make_panel):
    panel, calls, _ = make_panel()
    panel.on_pycmd("bogus")
    assert calls == []


def test_on_bridge_command_delegates_to_on_pycmd(make_panel):
    panel, calls, _ = make_panel()
    panel._on_bridge_command("stop")
    assert calls == [("stop",)]
