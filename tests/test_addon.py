"""Tests for the add-on entry point's controller (MistralTutorAddOn).

Patterns follow tests/test_entrypoint.py: methods are exercised without
running ``__init__`` via ``object.__new__(MistralTutorAddOn)`` plus
duck-typed SimpleNamespace fakes, and the module globals the entry point
reads (``gui_hooks``, ``QShortcut``/``QKeySequence``, ``QTimer``,
``SettingsDialog``, ``shutil``) are replaced with ``monkeypatch``. No real
Qt/Anki objects are injected into sys.modules; the codebase's guard-imports
keep everything importable outside Anki.
"""

import os
import sys
from types import SimpleNamespace

import mistral_tutor as entrypoint
from mistral_tutor import (
    DB_FILENAME,
    MistralTutorAddOn,
    RequestMode,
    Side,
    _after_ui_update,
    _migrate_legacy_file,
    _register_toolbar_hook,
)
from mistral_tutor.config import SECRETS_FILENAME
from mistral_tutor.storage import ChatMessage


# ---------------------------------------------------------------------------
# Shared fakes
# ---------------------------------------------------------------------------


class FakeHook:
    """Records appended handlers; ``fail=True`` makes append raise."""

    def __init__(self, fail=False):
        self.handlers = []
        self.fail = fail

    def append(self, handler):
        if self.fail:
            raise RuntimeError("hook error")
        self.handlers.append(handler)


class FakeSignal:
    """Duck-typed Qt signal: connect() records slots, emit() invokes them."""

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in self.slots:
            slot(*args)


class FakeKeySequence:
    def __init__(self, spec):
        self.spec = spec


class FakeShortcut:
    instances = []

    def __init__(self, key_sequence, parent):
        self.key_sequence = key_sequence
        self.parent = parent
        self.activated = FakeSignal()
        FakeShortcut.instances.append(self)


class FakePanel:
    """Records every panel call the add-on makes."""

    def __init__(self, mw, **kwargs):
        self.mw = mw
        self.kwargs = kwargs
        self.calls = []

    def set_status(self, message):
        self.calls.append(("set_status", message))

    def load_conversation(self, card_id, side):
        self.calls.append(("load_conversation", card_id, side))

    def set_idle(self):
        self.calls.append(("set_idle",))

    def toggle(self):
        self.calls.append(("toggle",))

    def expand(self):
        self.calls.append(("expand",))

    def append_token(self, chunk):
        self.calls.append(("append_token", chunk))

    def append_explanation_token(self, chunk):
        self.calls.append(("append_explanation_token", chunk))

    def finish_streaming(self):
        self.calls.append(("finish_streaming",))

    def show_explanation(self, side, text):
        self.calls.append(("show_explanation", side, text))

    def begin_explanation_stream(self, side):
        self.calls.append(("begin_explanation_stream", side))


def patch_runtime(monkeypatch, hooks):
    """Replace the Anki/Qt module globals with fakes; returns the panel list.

    ``SidePanel`` is faked because the real class requires the Anki runtime
    (its outside-Anki placeholder raises). Everything else constructed in
    ``__init__`` (Config, storages, SourceIndex, ContextBuilder,
    MistralWorker) is the real, Qt-free code.
    """
    monkeypatch.setattr(entrypoint, "ANKI_AVAILABLE", False)
    monkeypatch.setattr(entrypoint, "gui_hooks", hooks)
    monkeypatch.setattr(entrypoint, "QKeySequence", FakeKeySequence)
    monkeypatch.setattr(entrypoint, "QShortcut", FakeShortcut)
    FakeShortcut.instances = []
    panels = []

    def panel_factory(mw, **kwargs):
        panel = FakePanel(mw, **kwargs)
        panels.append(panel)
        return panel

    monkeypatch.setattr(entrypoint, "SidePanel", panel_factory)
    return panels


def make_reviewer_hooks(**extra):
    hooks = SimpleNamespace(
        reviewer_did_show_question=FakeHook(),
        reviewer_did_show_answer=FakeHook(),
        reviewer_will_end=FakeHook(),
        state_did_change=FakeHook(),
    )
    for name, hook in extra.items():
        setattr(hooks, name, hook)
    return hooks


# ---------------------------------------------------------------------------
# Reviewer hooks: side tracking + conversation loading
# ---------------------------------------------------------------------------


def test_on_show_question_sets_side_and_loads_conversation():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.panel = SimpleNamespace(
        load_conversation=lambda card_id, side: calls.append((card_id, side))
    )
    addon.on_show_question(SimpleNamespace(id=11))
    assert addon.side is Side.QUESTION
    assert calls == [(11, "question")]


def test_on_show_answer_sets_side_and_loads_conversation():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.panel = SimpleNamespace(
        load_conversation=lambda card_id, side: calls.append((card_id, side))
    )
    addon.on_show_answer(SimpleNamespace(id=12))
    assert addon.side is Side.ANSWER
    assert calls == [(12, "answer")]


def test_on_reviewer_will_end_sets_panel_idle():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.panel = SimpleNamespace(set_idle=lambda: calls.append("idle"))
    addon.on_reviewer_will_end()
    assert calls == ["idle"]


def test_register_hooks_appends_guarded_handlers(monkeypatch):
    hooks = make_reviewer_hooks()
    monkeypatch.setattr(entrypoint, "gui_hooks", hooks)
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.panel = SimpleNamespace(
        load_conversation=lambda card_id, side: calls.append(("load", card_id, side)),
        set_idle=lambda: calls.append(("idle",)),
    )

    addon.register_hooks()

    assert len(hooks.reviewer_did_show_question.handlers) == 1
    assert len(hooks.reviewer_did_show_answer.handlers) == 1
    assert len(hooks.reviewer_will_end.handlers) == 1
    assert len(hooks.state_did_change.handlers) == 1
    # The appended handlers are wired to the real callbacks (via _guard).
    hooks.reviewer_did_show_question.handlers[0](SimpleNamespace(id=5))
    assert addon.side is Side.QUESTION
    assert calls == [("load", 5, "question")]
    hooks.reviewer_will_end.handlers[0]()
    assert calls[-1] == ("idle",)


# ---------------------------------------------------------------------------
# Panel / worker actions
# ---------------------------------------------------------------------------


def test_toggle_panel_delegates_to_panel():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.panel = SimpleNamespace(toggle=lambda: calls.append("toggle"))
    addon.toggle_panel()
    assert calls == ["toggle"]


def test_on_stop_cancels_worker():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.worker = SimpleNamespace(cancel=lambda: calls.append("cancel"))
    addon.on_stop()
    assert calls == ["cancel"]


# ---------------------------------------------------------------------------
# Anki helpers: deck name + current card
# ---------------------------------------------------------------------------


def test_deck_name_resolves_through_collection():
    addon = object.__new__(MistralTutorAddOn)
    addon.mw = SimpleNamespace(
        col=SimpleNamespace(decks=SimpleNamespace(name=lambda did: f"Deck::{did}"))
    )
    assert addon._deck_name(SimpleNamespace(did=3)) == "Deck::3"


def test_deck_name_returns_empty_string_on_any_error():
    def bad_name(did):
        raise RuntimeError("no such deck")

    addon = object.__new__(MistralTutorAddOn)
    addon.mw = SimpleNamespace(col=SimpleNamespace(decks=SimpleNamespace(name=bad_name)))
    assert addon._deck_name(SimpleNamespace(did=3)) == ""
    addon.mw = SimpleNamespace(col=None)
    assert addon._deck_name(SimpleNamespace(did=3)) == ""


def test_current_card_returns_reviewer_card():
    card = SimpleNamespace(id=1)
    addon = object.__new__(MistralTutorAddOn)
    addon.mw = SimpleNamespace(reviewer=SimpleNamespace(card=card))
    assert addon._current_card() is card


def test_current_card_is_none_without_reviewer_or_card():
    addon = object.__new__(MistralTutorAddOn)
    addon.mw = SimpleNamespace()  # no reviewer attribute at all
    assert addon._current_card() is None
    addon.mw = SimpleNamespace(reviewer=None)
    assert addon._current_card() is None
    addon.mw = SimpleNamespace(reviewer=SimpleNamespace())  # no card attribute
    assert addon._current_card() is None


# ---------------------------------------------------------------------------
# Worker signal wiring and handlers
# ---------------------------------------------------------------------------


def test_connect_worker_signals_connects_four_handlers():
    addon = object.__new__(MistralTutorAddOn)
    addon.worker = SimpleNamespace(
        tokenReceived=FakeSignal(),
        requestFinished=FakeSignal(),
        errorOccurred=FakeSignal(),
        retryNotice=FakeSignal(),
    )
    addon._connect_worker_signals()
    for name in ("tokenReceived", "requestFinished", "errorOccurred", "retryNotice"):
        assert len(getattr(addon.worker, name).slots) == 1, name
    # The connected slots are guarded wrappers around the real handlers.
    statuses = []
    addon.panel = SimpleNamespace(set_status=lambda m: statuses.append(m))
    addon.worker.retryNotice.slots[0](2)
    assert len(statuses) == 1
    assert "attempt 2" in statuses[0]


def test_on_token_routes_to_explanation_stream_in_explain_mode():
    chunks = []
    addon = object.__new__(MistralTutorAddOn)
    addon.worker = SimpleNamespace(last_mode=RequestMode.EXPLAIN)
    addon.panel = SimpleNamespace(
        append_explanation_token=lambda c: chunks.append(("explain", c)),
        append_token=lambda c: chunks.append(("chat", c)),
    )
    addon._on_token("chunk one")
    assert chunks == [("explain", "chunk one")]


def test_on_token_routes_to_chat_stream_in_chat_mode():
    chunks = []
    addon = object.__new__(MistralTutorAddOn)
    addon.worker = SimpleNamespace(last_mode=RequestMode.CHAT)
    addon.panel = SimpleNamespace(
        append_explanation_token=lambda c: chunks.append(("explain", c)),
        append_token=lambda c: chunks.append(("chat", c)),
    )
    addon._on_token("chunk two")
    assert chunks == [("chat", "chunk two")]


def test_on_retry_notice_status_contains_attempt_number():
    statuses = []
    addon = object.__new__(MistralTutorAddOn)
    addon.panel = SimpleNamespace(set_status=lambda m: statuses.append(m))
    addon._on_retry_notice(3)
    assert len(statuses) == 1
    assert "rate limit" in statuses[0]
    assert "attempt 3" in statuses[0]


def test_on_request_finished_chat_appends_assistant_message():
    calls = []
    card = SimpleNamespace(id=7)
    addon = object.__new__(MistralTutorAddOn)
    addon.worker = SimpleNamespace(last_mode=RequestMode.CHAT)
    addon._current_card = lambda: card
    addon.history_storage = SimpleNamespace(
        append=lambda card_id, message: calls.append(("append", card_id, message))
    )
    addon.panel = SimpleNamespace(finish_streaming=lambda: calls.append(("finish",)))

    addon._on_request_finished("full answer text")

    assert calls[0][0] == "append"
    _, card_id, message = calls[0]
    assert card_id == 7
    assert isinstance(message, ChatMessage)
    assert message.role == "assistant"
    assert message.content == "full answer text"
    assert calls[1] == ("finish",)


def test_on_request_finished_chat_skips_storage_when_text_empty():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.worker = SimpleNamespace(last_mode=RequestMode.CHAT)
    addon._current_card = lambda: SimpleNamespace(id=7)
    addon.history_storage = SimpleNamespace(
        append=lambda card_id, message: calls.append(("append", card_id, message))
    )
    addon.panel = SimpleNamespace(finish_streaming=lambda: calls.append(("finish",)))

    addon._on_request_finished("   ")

    assert calls == [("finish",)]


def test_on_request_finished_chat_skips_storage_without_card():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.worker = SimpleNamespace(last_mode=RequestMode.CHAT)
    addon._current_card = lambda: None
    addon.history_storage = SimpleNamespace(
        append=lambda card_id, message: calls.append(("append", card_id, message))
    )
    addon.panel = SimpleNamespace(finish_streaming=lambda: calls.append(("finish",)))

    addon._on_request_finished("some reply")

    assert calls == [("finish",)]


# ---------------------------------------------------------------------------
# Chat flow: on_user_message
# ---------------------------------------------------------------------------


def test_on_user_message_without_card_shows_status():
    statuses = []
    requests = []
    addon = object.__new__(MistralTutorAddOn)
    addon._current_card = lambda: None
    addon.panel = SimpleNamespace(set_status=lambda m: statuses.append(m))
    addon.worker = SimpleNamespace(start_request=lambda **kw: requests.append(kw))

    addon.on_user_message("hello")

    assert statuses == ["No card under review."]
    assert requests == []


def test_on_user_message_appends_user_message_and_starts_chat_request():
    calls = []
    card = SimpleNamespace(id=7)
    snapshot = object()
    block = SimpleNamespace(render=lambda: "rendered context")
    history = [ChatMessage(role="user", content="earlier question")]
    addon = object.__new__(MistralTutorAddOn)
    addon._current_card = lambda: card
    addon.side = Side.QUESTION
    addon.config = SimpleNamespace(max_history_turns=6)
    addon.history_storage = SimpleNamespace(
        load=lambda card_id, max_turns: calls.append(("load", card_id, max_turns)) or history,
        append=lambda card_id, message: calls.append(("append", card_id, message)),
    )
    addon.panel = SimpleNamespace(set_status=lambda m: calls.append(("status", m)))
    addon.context_builder = SimpleNamespace(
        snapshot_card=lambda c, side: calls.append(("snapshot", c, side)) or snapshot,
        build_from_snapshot=lambda snap, question_text: calls.append(
            ("build", snap, question_text)
        )
        or block,
    )
    addon.worker = SimpleNamespace(start_request=lambda **kw: calls.append(("request", kw)))

    addon.on_user_message("Explain photosynthesis")

    # History is loaded BEFORE the new message is appended.
    assert calls[0] == ("load", 7, 6)
    assert calls[1][0] == "append"
    assert calls[1][1] == 7
    message = calls[1][2]
    assert isinstance(message, ChatMessage)
    assert message.role == "user"
    assert message.content == "Explain photosynthesis"
    assert calls[2][0] == "status"
    assert "Indexing sources" in calls[2][1]
    assert calls[3] == ("snapshot", card, Side.QUESTION)
    kind, kwargs = calls[4]
    assert kind == "request"
    assert kwargs["mode"] is RequestMode.CHAT
    assert kwargs["history"] is history
    assert kwargs["user_message"] == "Explain photosynthesis"
    # Context rendering is deferred to the worker thread.
    assert len(calls) == 5
    assert kwargs["context_block_text"]() == "rendered context"
    assert calls[5] == ("build", snapshot, "Explain photosynthesis")


# ---------------------------------------------------------------------------
# Explain flow: regenerate + storage-miss branch
# ---------------------------------------------------------------------------


def test_on_explain_after_open_without_card_shows_status():
    statuses = []
    addon = object.__new__(MistralTutorAddOn)
    addon._current_card = lambda: None
    addon.panel = SimpleNamespace(set_status=lambda m: statuses.append(m))
    addon._on_explain_after_open()
    assert statuses == ["No card under review."]


def test_on_explain_after_open_storage_miss_starts_explain_request():
    calls = []
    card = SimpleNamespace(id=7)
    addon = object.__new__(MistralTutorAddOn)
    addon._current_card = lambda: card
    addon.side = Side.ANSWER
    addon.explain_storage = SimpleNamespace(
        get=lambda card_id, side: calls.append(("get", card_id, side)) or None
    )
    addon._start_explain_request = lambda c, side: calls.append(("start", c, side))

    addon._on_explain_after_open()

    assert calls == [("get", 7, "answer"), ("start", card, Side.ANSWER)]


def test_on_regenerate_expands_then_runs_after_ui_yield(monkeypatch):
    monkeypatch.setattr(entrypoint, "QTimer", None)  # synchronous outside Anki
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.panel = SimpleNamespace(expand=lambda: calls.append("expand"))
    addon._on_regenerate_after_open = lambda: calls.append("after_open")

    addon.on_regenerate()

    assert calls == ["expand", "after_open"]


def test_on_regenerate_after_open_without_card_shows_status():
    statuses = []
    addon = object.__new__(MistralTutorAddOn)
    addon._current_card = lambda: None
    addon.panel = SimpleNamespace(set_status=lambda m: statuses.append(m))
    addon._on_regenerate_after_open()
    assert statuses == ["No card under review."]


def test_on_regenerate_after_open_starts_explain_request():
    calls = []
    card = SimpleNamespace(id=7)
    addon = object.__new__(MistralTutorAddOn)
    addon._current_card = lambda: card
    addon.side = Side.QUESTION
    addon._start_explain_request = lambda c, side: calls.append((c, side))

    addon._on_regenerate_after_open()

    assert calls == [(card, Side.QUESTION)]


# ---------------------------------------------------------------------------
# _after_ui_update: synchronous without QTimer, deferred with one
# ---------------------------------------------------------------------------


def test_after_ui_update_runs_synchronously_without_qtimer(monkeypatch):
    monkeypatch.setattr(entrypoint, "QTimer", None)
    calls = []
    _after_ui_update(lambda: calls.append("ran"))
    assert calls == ["ran"]


def test_after_ui_update_defers_to_qtimer_when_available(monkeypatch):
    timer_calls = []

    class FakeQTimer:
        @staticmethod
        def singleShot(delay, callback):
            timer_calls.append((delay, callback))

    monkeypatch.setattr(entrypoint, "QTimer", FakeQTimer)
    calls = []
    _after_ui_update(lambda: calls.append("ran"))
    assert calls == []
    assert len(timer_calls) == 1
    delay, callback = timer_calls[0]
    assert delay == 0
    callback()
    assert calls == ["ran"]


def test_after_ui_update_guards_exceptions(monkeypatch, capsys):
    monkeypatch.setattr(entrypoint, "QTimer", None)

    def boom():
        raise ValueError("kaboom")

    _after_ui_update(boom)  # must not raise
    captured = capsys.readouterr()
    assert "kaboom" in captured.out
    assert captured.err == ""


# ---------------------------------------------------------------------------
# Settings dialog
# ---------------------------------------------------------------------------


class FakeSettingsDialog:
    instances = []
    exec_result = True

    def __init__(self, mw, config, on_save):
        self.mw = mw
        self.config = config
        self.on_save = on_save
        FakeSettingsDialog.instances.append(self)

    def exec(self):
        return self.exec_result


def make_settings_addon(monkeypatch, write_config):
    monkeypatch.setattr(entrypoint, "SettingsDialog", FakeSettingsDialog)
    FakeSettingsDialog.instances = []
    addon = object.__new__(MistralTutorAddOn)
    addon.mw = SimpleNamespace(
        addonManager=SimpleNamespace(writeConfig=write_config)
    )
    addon.config = SimpleNamespace()
    return addon


def test_open_settings_saves_config_via_on_save(monkeypatch):
    written = []
    addon = make_settings_addon(
        monkeypatch, lambda module, values: written.append((module, values))
    )
    FakeSettingsDialog.exec_result = True

    assert addon.open_settings() is True

    dialog = FakeSettingsDialog.instances[0]
    assert dialog.mw is addon.mw
    assert dialog.config is addon.config
    dialog.on_save({"model": "fake-test-model"})
    assert written == [("mistral_tutor", {"model": "fake-test-model"})]


def test_open_settings_returns_false_when_dialog_rejected(monkeypatch):
    addon = make_settings_addon(monkeypatch, lambda module, values: None)
    FakeSettingsDialog.exec_result = False
    assert addon.open_settings() is False


def test_open_settings_warns_when_write_config_fails(monkeypatch, capsys):
    def fail_write(module, values):
        raise RuntimeError("read-only config")

    addon = make_settings_addon(monkeypatch, fail_write)
    FakeSettingsDialog.exec_result = True
    addon.open_settings()

    FakeSettingsDialog.instances[0].on_save({"model": "fake-test-model"})  # must not raise
    captured = capsys.readouterr()
    assert "could not save config" in captured.out
    assert captured.err == ""


# ---------------------------------------------------------------------------
# Toolbar + shortcuts setup
# ---------------------------------------------------------------------------


def test_setup_toolbar_and_shortcuts_registers_shortcuts_and_hook(monkeypatch):
    monkeypatch.setattr(entrypoint, "QKeySequence", FakeKeySequence)
    monkeypatch.setattr(entrypoint, "QShortcut", FakeShortcut)
    monkeypatch.setattr(entrypoint, "QTimer", None)
    FakeShortcut.instances = []
    hook = FakeHook()
    monkeypatch.setattr(
        entrypoint, "gui_hooks", SimpleNamespace(top_toolbar_did_init_links=hook)
    )
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.mw = SimpleNamespace(reviewer=None)
    addon.config = SimpleNamespace(
        toggle_shortcut="Ctrl+Shift+M", explain_shortcut="Ctrl+Shift+E"
    )
    addon.panel = SimpleNamespace(
        toggle=lambda: calls.append("toggle"),
        expand=lambda: calls.append("expand"),
        set_status=lambda m: calls.append(("status", m)),
    )

    addon.setup_toolbar_and_shortcuts()

    assert [s.key_sequence.spec for s in FakeShortcut.instances] == [
        "Ctrl+Shift+M",
        "Ctrl+Shift+E",
    ]
    assert all(s.parent is addon.mw for s in FakeShortcut.instances)
    assert all(len(s.activated.slots) == 1 for s in FakeShortcut.instances)
    assert len(hook.handlers) == 1

    # Invoking the shortcut slots triggers the real actions.
    toggle_shortcut, explain_shortcut = FakeShortcut.instances
    toggle_shortcut.activated.slots[0]()
    assert calls == ["toggle"]
    explain_shortcut.activated.slots[0]()
    assert calls[1] == "expand"
    # No card under review (reviewer is None): Explain only sets a status.
    assert ("status", "No card under review.") in calls


def test_setup_toolbar_and_shortcuts_warns_on_failure(monkeypatch, capsys):
    class BrokenShortcut:
        def __init__(self, *args):
            raise RuntimeError("no Qt bindings")

    monkeypatch.setattr(entrypoint, "QShortcut", BrokenShortcut)
    monkeypatch.setattr(entrypoint, "QKeySequence", FakeKeySequence)
    monkeypatch.setattr(entrypoint, "gui_hooks", SimpleNamespace())  # no toolbar hooks
    addon = object.__new__(MistralTutorAddOn)
    addon.mw = SimpleNamespace()
    addon.config = SimpleNamespace(
        toggle_shortcut="Ctrl+Shift+M", explain_shortcut="Ctrl+Shift+E"
    )

    addon.setup_toolbar_and_shortcuts()

    captured = capsys.readouterr()
    assert "could not register shortcuts" in captured.out
    assert "no supported top-toolbar hook found" in captured.out
    assert captured.err == ""


def test_on_top_toolbar_links_appends_create_link_result():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.on_explain = lambda: calls.append("explain")
    links = []
    toolbar = SimpleNamespace(
        create_link=lambda cmd, label, func, tip=None, id=None: calls.append(
            (cmd, label, func, tip, id)
        )
        or "<a>Explain</a>"
    )

    addon._on_top_toolbar_links(links, toolbar)

    assert links == ["<a>Explain</a>"]
    cmd, label, func, tip, link_id = calls[0]
    assert cmd == "mistral_tutor_explain"
    assert label == "Explain"
    assert func is addon.on_explain
    assert link_id == "mistral_tutor_explain"
    assert "Ctrl+Shift+E" in tip


def test_on_top_toolbar_links_warns_on_error(capsys):
    addon = object.__new__(MistralTutorAddOn)

    def bad_create_link(*args, **kwargs):
        raise RuntimeError("no create_link API")

    addon._on_top_toolbar_links([], SimpleNamespace(create_link=bad_create_link))
    captured = capsys.readouterr()
    assert "could not add toolbar link" in captured.out
    assert captured.err == ""


def test_on_top_toolbar_init_first_signature_succeeds():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.on_explain = lambda: calls.append("explain")
    toolbar = SimpleNamespace(add_button=lambda **kwargs: calls.append(("kwargs", kwargs)))

    addon._on_top_toolbar_init(toolbar)

    assert len(calls) == 1
    kind, kwargs = calls[0]
    assert kind == "kwargs"
    assert kwargs["icon"] is None
    assert kwargs["label"] == "Explain"
    assert "Ctrl+Shift+E" in kwargs["tip"]
    assert kwargs["id"] == "mistral_tutor_explain"
    kwargs["cmd"]()
    assert calls[-1] == "explain"


def test_on_top_toolbar_init_falls_back_to_positional_signature():
    calls = []
    addon = object.__new__(MistralTutorAddOn)
    addon.on_explain = lambda: calls.append("explain")

    def add_button(*args, **kwargs):
        if kwargs:
            raise TypeError("old Anki signature")
        calls.append(("args", args))

    addon._on_top_toolbar_init(SimpleNamespace(add_button=add_button))

    assert calls[0][0] == "args"
    args = calls[0][1]
    assert args[0] is None
    assert args[1] == "Explain"
    assert args[2] == "Explain this card"
    assert args[3] is addon.on_explain
    assert args[4] == "mistral_tutor_explain"


def test_on_top_toolbar_init_warns_when_both_signatures_fail(capsys):
    addon = object.__new__(MistralTutorAddOn)

    def add_button(*args, **kwargs):
        raise RuntimeError("no such API")

    addon._on_top_toolbar_init(SimpleNamespace(add_button=add_button))
    captured = capsys.readouterr()
    assert "could not add toolbar button" in captured.out
    assert captured.err == ""


def test_register_toolbar_hook_warns_when_old_hook_append_fails():
    warnings = []
    hooks = SimpleNamespace(top_toolbar_did_init_append=FakeHook(fail=True))
    assert _register_toolbar_hook(hooks, "new", "old", warnings.append) is False
    assert any("top_toolbar_did_init_append" in w for w in warnings)


# ---------------------------------------------------------------------------
# Cross-platform helpers: vendor binary check + legacy file migration
# ---------------------------------------------------------------------------


def current_py_tag():
    return f"{sys.version_info.major}{sys.version_info.minor}"


def test_vendor_mismatches_flags_macos_binaries_on_linux(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    py = current_py_tag()
    (tmp_path / f"mod.cpython-{py}-x86_64-macosx.so").write_bytes(b"")
    (tmp_path / f"other.cpython-{py}-darwin.so").write_bytes(b"")

    problems = entrypoint.vendor_platform_mismatches(str(tmp_path))

    assert len(problems) == 2
    assert all("macOS binary" in p for p in problems)
    assert any("macosx" in p for p in problems)
    assert any("darwin" in p for p in problems)


def test_vendor_mismatches_flags_windows_binaries_on_linux(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    py = current_py_tag()
    (tmp_path / f"mod.cpython-{py}-win_amd64.so").write_bytes(b"")
    (tmp_path / f"other.cpython-{py}-win32.so").write_bytes(b"")
    (tmp_path / f"third.cpython-{py}.pyd").write_bytes(b"")

    problems = entrypoint.vendor_platform_mismatches(str(tmp_path))

    assert len(problems) == 3
    assert all("Windows binary" in p for p in problems)


def test_vendor_mismatches_ignores_macos_binary_on_macos(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    py = current_py_tag()
    (tmp_path / f"mod.cpython-{py}-x86_64-macosx.so").write_bytes(b"")
    assert entrypoint.vendor_platform_mismatches(str(tmp_path)) == []


def test_vendor_mismatches_ignores_pyd_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    py = current_py_tag()
    (tmp_path / f"mod.cpython-{py}.pyd").write_bytes(b"")
    assert entrypoint.vendor_platform_mismatches(str(tmp_path)) == []


def test_vendor_mismatches_python_tag_mismatch_takes_precedence_over_os(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "platform", "linux")
    py = current_py_tag()
    other = "398" if py != "398" else "397"
    # Wrong Python tag AND foreign OS: only the Python mismatch is reported
    # (the tag check `continue`s before the OS checks).
    (tmp_path / f"mod.cpython-{other}-x86_64-macosx.so").write_bytes(b"")

    problems = entrypoint.vendor_platform_mismatches(str(tmp_path))

    assert len(problems) == 1
    assert "built for Python" in problems[0]
    assert "macOS binary" not in problems[0]


def test_migrate_legacy_file_warns_when_move_fails(tmp_path, monkeypatch):
    addon = tmp_path / "addon"
    addon.mkdir()
    profile = tmp_path / "profile"
    profile.mkdir()
    legacy = addon / DB_FILENAME
    legacy.write_bytes(b"data")

    def fail_move(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(entrypoint.shutil, "move", fail_move)
    warnings = []

    _migrate_legacy_file(str(addon), str(profile), DB_FILENAME, warnings.append)

    assert len(warnings) == 1
    assert "could not move legacy" in warnings[0]
    assert DB_FILENAME in warnings[0]
    assert "disk full" in warnings[0]
    assert legacy.read_bytes() == b"data"  # untouched on failure


# ---------------------------------------------------------------------------
# MistralTutorAddOn.__init__ with a fully faked Anki runtime
# ---------------------------------------------------------------------------


def test_init_happy_path_constructs_and_wires_components(tmp_path, monkeypatch, capsys):
    addon_folder = tmp_path / "addon"
    addon_folder.mkdir()
    profile_folder = tmp_path / "profile"
    profile_folder.mkdir()
    config_actions = []
    mw = SimpleNamespace(
        addonManager=SimpleNamespace(
            addonFolder=lambda module: str(addon_folder),
            getConfig=lambda module: {"temperature": 0.7},
            setConfigAction=lambda module, fn: config_actions.append((module, fn)),
            writeConfig=lambda module, values: None,
        ),
        pm=SimpleNamespace(profileFolder=lambda: str(profile_folder)),
        col=None,
        reviewer=None,
    )
    hooks = make_reviewer_hooks(
        top_toolbar_did_init_links=FakeHook(), profile_did_open=FakeHook()
    )
    panels = patch_runtime(monkeypatch, hooks)

    addon = MistralTutorAddOn(mw)

    # Folders: user data (database, secrets) lives in the profile folder.
    assert addon.mw is mw
    assert addon._addon_folder == str(addon_folder)
    assert addon._user_dir == str(profile_folder)
    assert addon._db_path == os.path.join(str(profile_folder), DB_FILENAME)

    # Config, storage, index, builder, worker are the real Qt-free classes.
    assert addon.config.temperature == 0.7
    assert addon.history_storage.db_path == addon._db_path
    assert addon.explain_storage.db_path == addon._db_path
    assert addon.source_cache.db_path == addon._db_path
    assert addon.source_index.cache is addon.source_cache
    assert addon.context_builder.config is addon.config
    assert addon.context_builder.source_index is addon.source_index
    assert addon.context_builder._deck_name_resolver == addon._deck_name
    assert addon.worker.config is addon.config

    # Panel built with the shared history storage and guarded callbacks.
    assert len(panels) == 1
    panel = panels[0]
    assert addon.panel is panel
    assert panel.mw is mw
    assert panel.kwargs["history_storage"] is addon.history_storage
    for name in ("on_user_message", "on_regenerate", "on_stop", "on_settings"):
        assert callable(panel.kwargs[name]), name

    # Reviewer state.
    assert addon.side is Side.QUESTION
    assert addon._pending_explain is None

    # Hooks and the add-ons list Config action are registered.
    for name in (
        "reviewer_did_show_question",
        "reviewer_did_show_answer",
        "reviewer_will_end",
        "state_did_change",
        "top_toolbar_did_init_links",
        "profile_did_open",
    ):
        assert len(getattr(hooks, name).handlers) == 1, name
    assert len(config_actions) == 1
    module, action = config_actions[0]
    assert module == "mistral_tutor"
    assert callable(action)

    # Shortcuts created from the configured key sequences.
    assert [s.key_sequence.spec for s in FakeShortcut.instances] == [
        addon.config.toggle_shortcut,
        addon.config.explain_shortcut,
    ]
    assert all(s.parent is mw for s in FakeShortcut.instances)

    # Diagnostics go to stdout, never stderr.
    captured = capsys.readouterr()
    assert "add-on loaded on Python" in captured.out
    assert "initialized OK" in captured.out
    assert "vendored dependency problem" not in captured.out
    assert captured.err == ""


def test_init_wires_worker_signals_hooks_and_shortcuts(tmp_path, monkeypatch):
    addon_folder = tmp_path / "addon"
    addon_folder.mkdir()
    profile_folder = tmp_path / "profile"
    profile_folder.mkdir()
    mw = SimpleNamespace(
        addonManager=SimpleNamespace(
            addonFolder=lambda module: str(addon_folder),
            getConfig=lambda module: None,
            setConfigAction=lambda module, fn: None,
            writeConfig=lambda module, values: None,
        ),
        pm=SimpleNamespace(profileFolder=lambda: str(profile_folder)),
        col=None,
        reviewer=None,
    )
    hooks = make_reviewer_hooks(
        top_toolbar_did_init_links=FakeHook(), profile_did_open=FakeHook()
    )
    panels = patch_runtime(monkeypatch, hooks)
    monkeypatch.setattr(entrypoint, "QTimer", None)  # synchronous UI yield
    addon = MistralTutorAddOn(mw)
    panel = panels[0]

    # Worker signals are connected to the add-on's handlers (real stub
    # signals from api.py record slots and invoke them on emit).
    addon.worker.retryNotice.emit(2)
    assert any(
        c[0] == "set_status" and "attempt 2" in c[1] for c in panel.calls
    )
    addon.worker.tokenReceived.emit("chunk")
    assert ("append_token", "chunk") in panel.calls  # last_mode defaults to CHAT
    addon.worker.requestFinished.emit("done")
    assert ("finish_streaming",) in panel.calls
    addon.worker.errorOccurred.emit("boom")
    assert ("set_status", "boom") in panel.calls

    # Reviewer hooks drive the panel and track the visible side.
    card = SimpleNamespace(id=42, did=1)
    hooks.reviewer_did_show_question.handlers[0](card)
    assert addon.side is Side.QUESTION
    assert ("load_conversation", 42, "question") in panel.calls
    hooks.reviewer_did_show_answer.handlers[0](card)
    assert addon.side is Side.ANSWER
    assert ("load_conversation", 42, "answer") in panel.calls
    hooks.reviewer_will_end.handlers[0]()
    hooks.state_did_change.handlers[0]("deckBrowser", "review")
    assert panel.calls.count(("set_idle",)) == 2

    # Shortcut slots invoke the panel actions; Explain with no card under
    # review only sets a status (QTimer None: runs synchronously).
    toggle_shortcut, explain_shortcut = FakeShortcut.instances
    toggle_shortcut.activated.slots[0]()
    assert ("toggle",) in panel.calls
    explain_shortcut.activated.slots[0]()
    assert ("expand",) in panel.calls
    assert ("set_status", "No card under review.") in panel.calls

    # profile_did_open defers first-run setup; with no collection open it
    # is a safe no-op.
    hooks.profile_did_open.handlers[0]()


def test_init_tolerates_missing_anki_apis(tmp_path, monkeypatch, capsys):
    migrations = []

    class MissingAddonManager:
        def addonFolder(self, module):
            raise RuntimeError("no addon folder API")

        def getConfig(self, module):
            raise RuntimeError("no config API")

    # No pm / col / reviewer attributes at all.
    mw = SimpleNamespace(addonManager=MissingAddonManager())
    # Reviewer hooks exist, but no toolbar hooks and no profile_did_open.
    hooks = make_reviewer_hooks()
    # Keep the fallbacks away from the real add-on folder: the legacy-file
    # migration and the vendor scan are replaced with recorders.
    monkeypatch.setattr(
        entrypoint, "_migrate_legacy_file", lambda *args: migrations.append(args)
    )
    monkeypatch.setattr(
        entrypoint, "vendor_platform_mismatches", lambda folder: ["fake-test problem"]
    )
    panels = patch_runtime(monkeypatch, hooks)

    addon = MistralTutorAddOn(mw)

    # Without a profile folder the add-on folder is the fallback user dir.
    assert addon._user_dir == addon._addon_folder
    assert addon._db_path == os.path.join(addon._addon_folder, DB_FILENAME)
    assert [m[2] for m in migrations] == [DB_FILENAME, SECRETS_FILENAME]
    # getConfig failed -> default config values.
    assert addon.config.model == "mistral-small-latest"
    assert len(panels) == 1

    captured = capsys.readouterr()
    assert "vendored dependency problem: fake-test problem" in captured.out
    assert "could not register config action" in captured.out
    assert "no supported top-toolbar hook found" in captured.out
    assert "could not register shortcuts" not in captured.out
    assert "initialized OK" in captured.out
    assert captured.err == ""
