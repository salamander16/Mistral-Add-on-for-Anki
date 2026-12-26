"""Tests for the entry point's Anki-version-tolerant helpers."""

from types import SimpleNamespace

import pytest

import mistral_tutor as entrypoint
from mistral_tutor import (
    NOTE_TYPE_FIELDS,
    NOTE_TYPE_NAME,
    MistralTutorAddOn,
    RequestMode,
    Side,
    _guard,
    _make_explain_link,
    _register_config_action,
    _register_profile_open_hook,
    _register_toolbar_hook,
)


# ---------------------------------------------------------------------------
# Toolbar hook registration across Anki versions (26.11 renamed the hook)
# ---------------------------------------------------------------------------


class FakeHook:
    def __init__(self, fail=False):
        self.handlers = []
        self.fail = fail

    def append(self, handler):
        if self.fail:
            raise RuntimeError("hook error")
        self.handlers.append(handler)


class FakeHooks:
    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


def test_register_toolbar_hook_prefers_new_hook():
    new, old = FakeHook(), FakeHook()
    hooks = FakeHooks(top_toolbar_did_init_links=new, top_toolbar_did_init_append=old)
    assert _register_toolbar_hook(hooks, "new_handler", "old_handler", lambda m: None) is True
    assert new.handlers == ["new_handler"]
    assert old.handlers == []


def test_register_toolbar_hook_falls_back_to_old_hook():
    old = FakeHook()
    hooks = FakeHooks(top_toolbar_did_init_append=old)  # pre-26.11 Anki
    assert _register_toolbar_hook(hooks, "new_handler", "old_handler", lambda m: None) is True
    assert old.handlers == ["old_handler"]


def test_register_toolbar_hook_falls_back_when_new_hook_fails():
    new, old = FakeHook(fail=True), FakeHook()
    hooks = FakeHooks(top_toolbar_did_init_links=new, top_toolbar_did_init_append=old)
    warnings = []
    assert _register_toolbar_hook(hooks, "n", "o", warnings.append) is True
    assert old.handlers == ["o"]
    assert any("top_toolbar_did_init_links" in w for w in warnings)


def test_register_toolbar_hook_returns_false_when_no_hook_exists():
    assert _register_toolbar_hook(FakeHooks(), "n", "o", lambda m: None) is False
    assert _register_toolbar_hook(object(), "n", "o", lambda m: None) is False


def test_make_explain_link_uses_create_link():
    calls = []

    class FakeToolbar:
        def create_link(self, cmd, label, func, tip=None, id=None):
            calls.append((cmd, label, func, tip, id))
            return "<a>link</a>"

    def on_explain():
        pass

    link = _make_explain_link(FakeToolbar(), on_explain)
    assert link == "<a>link</a>"
    cmd, label, func, tip, link_id = calls[0]
    assert cmd == "mistral_tutor_explain"
    assert label == "Explain"
    assert func is on_explain
    assert link_id == "mistral_tutor_explain"
    assert "Ctrl+Shift+E" in tip


# ---------------------------------------------------------------------------
# Config button action (add-ons list "Config" -> our settings dialog)
# ---------------------------------------------------------------------------


class FakeAddonManager:
    def __init__(self, fail=False):
        self.registered = []
        self.fail = fail

    def setConfigAction(self, module, fn):
        if self.fail:
            raise RuntimeError("no such API")
        self.registered.append((module, fn))


class FakeMwWithAddons:
    def __init__(self, fail=False):
        self.addonManager = FakeAddonManager(fail)


def test_register_config_action_success():
    mw = FakeMwWithAddons()
    warnings = []
    assert _register_config_action(mw, "mistral_tutor", "fn", warnings.append) is True
    assert mw.addonManager.registered == [("mistral_tutor", "fn")]
    assert warnings == []


def test_register_config_action_failure_warns():
    mw = FakeMwWithAddons(fail=True)
    warnings = []
    assert _register_config_action(mw, "mistral_tutor", "fn", warnings.append) is False
    assert any("config action" in w for w in warnings)


# ---------------------------------------------------------------------------
# First-run note type creation (deferred to profile_did_open: mw.col is None
# while add-ons load)
# ---------------------------------------------------------------------------


def test_register_profile_open_hook_success():
    hook = FakeHook()
    hooks = FakeHooks(profile_did_open=hook)
    assert _register_profile_open_hook(hooks, "handler", lambda m: None) is True
    assert hook.handlers == ["handler"]


def test_register_profile_open_hook_missing_or_failing():
    assert _register_profile_open_hook(FakeHooks(), "h", lambda m: None) is False
    hook = FakeHook(fail=True)
    warnings = []
    assert _register_profile_open_hook(FakeHooks(profile_did_open=hook), "h", warnings.append) is False
    assert any("profile_did_open" in w for w in warnings)


class FakeModels:
    """Records the note-type creation calls on_first_run makes."""

    def __init__(self, existing=None):
        self.existing = existing
        self.calls = []

    def by_name(self, name):
        self.calls.append(("by_name", name))
        return self.existing

    def new(self, name):
        self.calls.append(("new", name))
        return {"name": name}

    def new_field(self, name):
        self.calls.append(("new_field", name))
        return {"name": name}

    def add_field(self, note_type, field):
        self.calls.append(("add_field", field["name"]))

    def new_template(self, name):
        self.calls.append(("new_template", name))
        return {"name": name}

    def add_template(self, note_type, template):
        self.calls.append(("add_template", template["name"], template["qfmt"], template["afmt"]))

    def add_dict(self, note_type):
        self.calls.append(("add_dict", note_type["name"]))


def fake_addon_with_models(models):
    return SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(models=models)))


def test_on_first_run_creates_note_type_with_sources_field():
    models = FakeModels()
    MistralTutorAddOn.on_first_run(fake_addon_with_models(models))
    assert ("new", NOTE_TYPE_NAME) in models.calls
    added_fields = [c[1] for c in models.calls if c[0] == "add_field"]
    assert added_fields == list(NOTE_TYPE_FIELDS)  # Front, Back, Sources
    templates = [c for c in models.calls if c[0] == "add_template"]
    assert len(templates) == 1
    assert "{{Front}}" in templates[0][2]
    assert "{{Back}}" in templates[0][3]
    assert ("add_dict", NOTE_TYPE_NAME) in models.calls


def test_on_first_run_noop_when_note_type_exists():
    models = FakeModels(existing={"name": NOTE_TYPE_NAME})
    MistralTutorAddOn.on_first_run(fake_addon_with_models(models))
    assert not any(c[0] == "new" for c in models.calls)


def test_on_first_run_without_collection_is_safe_noop():
    fake = SimpleNamespace(mw=SimpleNamespace(col=None))
    assert MistralTutorAddOn.on_first_run(fake) is None  # must not raise


def test_on_first_run_swallows_errors(capsys):
    class BadModels:
        def by_name(self, name):
            raise RuntimeError("boom")

    MistralTutorAddOn.on_first_run(fake_addon_with_models(BadModels()))  # must not raise
    captured = capsys.readouterr()
    assert "could not create note type" in captured.out
    assert captured.err == ""  # Anki hooks stderr: writes there open its error dialog


def test_on_error_updates_panel_and_logs_to_console(capsys):
    calls = []
    fake = SimpleNamespace(
        _pending_explain=(1, "question"),
        panel=SimpleNamespace(
            finish_streaming=lambda: calls.append("finish"),
            set_status=lambda m: calls.append(("status", m)),
        ),
    )
    MistralTutorAddOn._on_error(fake, "boom")
    assert fake._pending_explain is None
    assert calls == ["finish", ("status", "boom")]
    captured = capsys.readouterr()
    assert "boom" in captured.out  # console log for closed panel
    assert captured.err == ""


# ---------------------------------------------------------------------------
# _guard: every Anki-facing callback logs a full traceback on failure
# ---------------------------------------------------------------------------


def test_guard_passes_through_on_success():
    assert _guard(lambda: 42)() == 42
    assert _guard(lambda a, b: a + b)(1, 2) == 3


def test_guard_logs_full_traceback_and_returns_none(capsys):
    def boom():
        raise ValueError("kaboom")

    assert _guard(boom)() is None
    captured = capsys.readouterr()
    assert "Traceback" in captured.out
    assert "kaboom" in captured.out
    assert "boom" in captured.out  # function name in the log line
    assert captured.err == ""  # never stderr: Anki turns stderr writes into its error dialog


# ---------------------------------------------------------------------------
# state_did_change: Anki 26.11 supplies plain string states
# ---------------------------------------------------------------------------


def test_state_did_change_keeps_composer_enabled_in_review():
    calls = []
    fake = SimpleNamespace(panel=SimpleNamespace(set_idle=lambda: calls.append("idle")))

    MistralTutorAddOn._on_state_did_change(fake, "review", "overview")

    assert calls == []


def test_state_did_change_disables_composer_outside_review():
    calls = []
    fake = SimpleNamespace(panel=SimpleNamespace(set_idle=lambda: calls.append("idle")))

    MistralTutorAddOn._on_state_did_change(fake, "deckBrowser", "review")

    assert calls == ["idle"]


def test_state_did_change_still_accepts_object_states():
    calls = []
    fake = SimpleNamespace(panel=SimpleNamespace(set_idle=lambda: calls.append("idle")))

    MistralTutorAddOn._on_state_did_change(fake, SimpleNamespace(state="review"), "overview")

    assert calls == []


def test_addon_refuses_synchronous_worker_fallback_inside_anki(monkeypatch):
    monkeypatch.setattr(entrypoint, "ANKI_AVAILABLE", True)
    monkeypatch.setattr(entrypoint, "API_QT_AVAILABLE", False)

    with pytest.raises(RuntimeError, match="GUI thread"):
        MistralTutorAddOn(object())


# ---------------------------------------------------------------------------
# Explain output uses the normal chat stream and is shown only on demand
# ---------------------------------------------------------------------------


def test_explain_opens_panel_then_runs_logic_after_ui_yield(monkeypatch):
    timer_calls = []

    class FakeQTimer:
        @staticmethod
        def singleShot(delay, callback):
            timer_calls.append((delay, callback))

    monkeypatch.setattr(entrypoint, "QTimer", FakeQTimer)
    calls = []
    card = SimpleNamespace(id=7)
    addon = object.__new__(MistralTutorAddOn)
    addon.panel = SimpleNamespace(
        expand=lambda: calls.append("expand"),
        show_explanation=lambda side, text: calls.append(("show", side, text)),
        set_status=lambda text: calls.append(("status", text)),
    )
    addon._current_card = lambda: card
    addon.side = Side.QUESTION
    addon.explain_storage = SimpleNamespace(
        get=lambda card_id, side: calls.append(("get", card_id, side))
        or SimpleNamespace(text="cached explanation")
    )

    addon.on_explain()

    assert calls == ["expand"]
    assert len(timer_calls) == 1
    assert timer_calls[0][0] == 0

    timer_calls[0][1]()

    assert calls == [
        "expand",
        ("get", 7, "question"),
        ("show", "question", "cached explanation"),
    ]


def test_explain_placeholder_and_snapshot_precede_background_context():
    calls = []
    block = SimpleNamespace(render=lambda: "rendered context")
    snapshot = object()
    addon = object.__new__(MistralTutorAddOn)
    addon._pending_explain = None
    addon.panel = SimpleNamespace(
        begin_explanation_stream=lambda side: calls.append(("begin", side)),
        set_status=lambda text: calls.append(("status", text)),
    )
    addon.context_builder = SimpleNamespace(
        snapshot_card=lambda card, side: calls.append(("snapshot", side)) or snapshot,
        build_from_snapshot=lambda value, question_text: calls.append(
            ("context", value, question_text)
        )
        or block,
    )
    addon.worker = SimpleNamespace(
        start_request=lambda **kwargs: calls.append(
            ("request", kwargs["mode"], kwargs["context_block_text"])
        )
    )

    addon._start_explain_request(SimpleNamespace(id=7), Side.QUESTION)

    assert calls[:3] == [
        ("begin", "question"),
        ("status", "Generating explanation…"),
        ("snapshot", "question"),
    ]
    assert calls[3][:2] == ("request", RequestMode.EXPLAIN)
    context_factory = calls[3][2]
    assert callable(context_factory)
    assert len(calls) == 4  # indexing/rendering has not run on the GUI thread

    assert context_factory() == "rendered context"
    assert calls[4] == ("context", snapshot, entrypoint.EXPLAIN_REQUEST_QUESTION)
    assert addon._pending_explain == (7, Side.QUESTION)


def test_explain_stream_finish_does_not_append_full_text_twice():
    calls = []
    fake = SimpleNamespace(
        worker=SimpleNamespace(last_mode=RequestMode.EXPLAIN),
        _pending_explain=(7, Side.QUESTION),
        explain_storage=SimpleNamespace(
            put=lambda card_id, side, text: calls.append(("put", card_id, side, text))
        ),
        panel=SimpleNamespace(
            finish_streaming=lambda: calls.append("finish"),
            show_explanation=lambda side, text: calls.append(("duplicate", side, text)),
        ),
    )

    MistralTutorAddOn._on_request_finished(fake, "streamed explanation")

    assert fake._pending_explain is None
    assert calls == [("put", 7, "question", "streamed explanation"), "finish"]


# ---------------------------------------------------------------------------
# Cross-platform helpers: vendor binary check + legacy file migration
# ---------------------------------------------------------------------------


def test_vendor_mismatches_flags_foreign_python_version(tmp_path):
    import sys as _sys

    py = f"{_sys.version_info.major}{_sys.version_info.minor}"
    other = "398" if py != "398" else "397"
    (tmp_path / f"mod.cpython-{other}-x86_64-linux-gnu.so").write_bytes(b"")
    # Matching tag and no OS keyword: clean on every platform.
    (tmp_path / f"ok.cpython-{py}.so").write_bytes(b"")
    (tmp_path / "pure_module.py").write_bytes(b"")

    problems = entrypoint.vendor_platform_mismatches(str(tmp_path))

    assert any(other in p for p in problems)
    assert not any(p.startswith("ok.") for p in problems)
    assert not any(p.startswith("pure_module.py") for p in problems)


def test_vendor_mismatches_flags_foreign_os(tmp_path, monkeypatch):
    import sys as _sys

    monkeypatch.setattr(_sys, "platform", "darwin")
    py = f"{_sys.version_info.major}{_sys.version_info.minor}"
    (tmp_path / f"mod.cpython-{py}-x86_64-linux-gnu.so").write_bytes(b"")

    problems = entrypoint.vendor_platform_mismatches(str(tmp_path))

    assert any("Linux binary" in p for p in problems)


def test_vendor_mismatches_missing_or_clean_dir(tmp_path):
    assert entrypoint.vendor_platform_mismatches(str(tmp_path / "nope")) == []
    (tmp_path / "pypdf").mkdir()
    assert entrypoint.vendor_platform_mismatches(str(tmp_path)) == []


def test_migrate_legacy_file_moves_once(tmp_path):
    addon = tmp_path / "addon"
    addon.mkdir()
    profile = tmp_path / "profile"
    profile.mkdir()
    (addon / "mistral_tutor.db").write_bytes(b"data")
    warnings = []

    entrypoint._migrate_legacy_file(str(addon), str(profile), "mistral_tutor.db", warnings.append)

    assert (profile / "mistral_tutor.db").read_bytes() == b"data"
    assert not (addon / "mistral_tutor.db").exists()
    assert any("moved" in w for w in warnings)


def test_migrate_legacy_file_keeps_existing_destination(tmp_path):
    addon = tmp_path / "addon"
    addon.mkdir()
    profile = tmp_path / "profile"
    profile.mkdir()
    (addon / "mistral_tutor.db").write_bytes(b"old")
    (profile / "mistral_tutor.db").write_bytes(b"new")

    entrypoint._migrate_legacy_file(str(addon), str(profile), "mistral_tutor.db", lambda m: None)

    assert (profile / "mistral_tutor.db").read_bytes() == b"new"
    assert (addon / "mistral_tutor.db").read_bytes() == b"old"


def test_migrate_legacy_file_noop_when_same_folder_or_missing(tmp_path):
    addon = tmp_path / "addon"
    addon.mkdir()
    warnings = []
    # Same folder: nothing to migrate.
    entrypoint._migrate_legacy_file(str(addon), str(addon), "x.db", warnings.append)
    # Missing legacy file: nothing to migrate.
    entrypoint._migrate_legacy_file(str(addon), str(tmp_path / "profile"), "x.db", warnings.append)
    assert warnings == []
