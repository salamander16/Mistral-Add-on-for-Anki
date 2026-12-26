"""Mistral Tutor — Anki add-on entry point.

Wires together the components:

- registers the reviewer hooks,
- sets up the toolbar Explain button and the Ctrl+Shift+M / Ctrl+Shift+E
  shortcuts,
- owns the SidePanel, ContextBuilder, MistralWorker, SourceIndex and the
  three storage classes,
- implements the Explain flow: storage check first, fixed API request only
  on a miss; Regenerate forces one fresh request,
- creates the "Mistral Tutor Basic" template note type on first run.

The whole module is import-safe outside Anki (all aqt imports are guarded)
so the package can be smoke-tested and scanned without an Anki runtime.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import sys
import traceback
from typing import List, Optional, Tuple

from .api import (  # noqa: E402
    EXPLAIN_REQUEST_ANSWER,
    EXPLAIN_REQUEST_QUESTION,
    QT_AVAILABLE as API_QT_AVAILABLE,
    MistralWorker,
    RequestMode,
)
from .config import Config, SECRETS_FILENAME, SettingsDialog  # noqa: E402
from .context import ContextBuilder, Side  # noqa: E402
from .panel import SidePanel  # noqa: E402
from .sources import SourceIndex  # noqa: E402
from .storage import (  # noqa: E402
    ChatHistoryStorage,
    ChatMessage,
    ExplainStorage,
    SourceCache,
)

try:
    from aqt import gui_hooks, mw  # type: ignore
    from aqt.qt import QKeySequence, QShortcut, QTimer  # type: ignore

    ANKI_AVAILABLE = True
except ImportError:  # pragma: no cover - outside Anki
    gui_hooks = None
    mw = None
    QKeySequence = QShortcut = QTimer = None
    ANKI_AVAILABLE = False

# Bundled third-party wheels (pypdf, keyring — both pure Python) are
# vendored in vendor/ because Anki uses its own Python interpreter. They go
# on sys.path ONLY inside Anki: outside Anki (tests, scripts) the system
# Python environment is used. Word/PowerPoint sources are parsed with the
# standard library, so no native binaries are needed on any OS.
if ANKI_AVAILABLE:
    _VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
    if os.path.isdir(_VENDOR_DIR) and _VENDOR_DIR not in sys.path:
        sys.path.insert(0, _VENDOR_DIR)

NOTE_TYPE_NAME = "Mistral Tutor Basic"
NOTE_TYPE_FIELDS = ("Front", "Back", "Sources")
DB_FILENAME = "mistral_tutor.db"


def _warn(message: str) -> None:
    """Visible warning on the console (start Anki from a terminal to see
    it). Failures must never be silent — silent excepts make UI wiring bugs
    undiagnosable.

    Must print to stdout, never stderr: Anki replaces sys.stderr with its
    own error handler while loading add-ons, and any write to it makes
    Anki 26.11 show its generic "Anki encountered a problem" dialog at
    startup (same issue as Migaku-Anki-Addon PR #128)."""
    print(f"Mistral Tutor: {message}")


def _guard(fn):
    """Wrap an Anki-facing callback so an exception logs a full traceback
    to the console instead of surfacing as an opaque error dialog."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            _warn(f"error in {getattr(fn, '__name__', fn)}:\n{traceback.format_exc()}")
        return None

    return wrapper


def _after_ui_update(callback) -> None:
    """Let Qt paint pending UI changes before starting heavy work."""
    guarded = _guard(callback)
    if QTimer is None:  # Outside Anki, keep tests and imports synchronous.
        guarded()
    else:
        QTimer.singleShot(0, guarded)


def vendor_platform_mismatches(vendor_dir: str) -> List[str]:
    """Describe native binaries in vendor/ that cannot load on this
    OS/Python. Foreign wheels are inert weight and cause confusing import
    errors, so the add-on warns about them at startup. Pure-Python wheels
    are portable and never reported."""
    problems: List[str] = []
    if not os.path.isdir(vendor_dir):
        return problems
    py_version = f"{sys.version_info.major}{sys.version_info.minor}"
    platform = sys.platform
    for name in sorted(os.listdir(vendor_dir)):
        path = os.path.join(vendor_dir, name)
        if not os.path.isfile(path):
            continue
        lower = name.lower()
        if not lower.endswith((".so", ".pyd", ".dylib", ".dll")):
            continue
        tag = re.search(r"(?:cpython-|cp)(\d{3})", lower)
        if tag and tag.group(1) != py_version:
            problems.append(
                f"{name}: built for Python {tag.group(1)}, but Anki runs {py_version}"
            )
            continue
        if platform != "linux" and "linux" in lower:
            problems.append(f"{name}: Linux binary, but this OS is {platform}")
        elif platform != "darwin" and ("macosx" in lower or "darwin" in lower):
            problems.append(f"{name}: macOS binary, but this OS is {platform}")
        elif platform != "win32" and (
            "win32" in lower or "win_amd64" in lower or lower.endswith(".pyd")
        ):
            problems.append(f"{name}: Windows binary, but this OS is {platform}")
    return problems


def _migrate_legacy_file(addon_folder: str, user_dir: str, filename: str, warn) -> None:
    """Move a user-data file from the add-on folder to the profile folder.

    Older versions stored the database and secrets.json next to the add-on
    code, which Anki wipes on update/reinstall. Existing users' files are
    moved once, only when the destination does not exist yet."""
    if os.path.normpath(addon_folder) == os.path.normpath(user_dir):
        return
    legacy = os.path.join(addon_folder, filename)
    destination = os.path.join(user_dir, filename)
    if not os.path.isfile(legacy) or os.path.exists(destination):
        return
    try:
        shutil.move(legacy, destination)
        warn(f"moved {filename} to the Anki profile folder")
    except OSError as exc:
        warn(f"could not move legacy {filename} to the profile folder: {exc}")


def _make_explain_link(toolbar, on_explain) -> str:
    """Build the toolbar Explain link (Anki 26.11+ create_link API).

    create_link(cmd, label, func, tip=None, id=None) returns an HTML link
    that fires pycmd(cmd) on click, with func as the handler."""
    return toolbar.create_link(
        "mistral_tutor_explain",
        "Explain",
        on_explain,
        tip="Explain this card with Mistral Tutor (Ctrl+Shift+E)",
        id="mistral_tutor_explain",
    )


def _register_toolbar_hook(hooks, on_links, on_init, warn) -> bool:
    """Register the top-toolbar hook across Anki versions.

    Anki 26.11+ exposes ``top_toolbar_did_init_links(links, toolbar)``;
    older versions expose ``top_toolbar_did_init_append(toolbar)`` (removed
    in 26.11). Returns True when a hook was registered."""
    new_hook = getattr(hooks, "top_toolbar_did_init_links", None)
    if new_hook is not None:
        try:
            new_hook.append(on_links)
            return True
        except Exception as exc:
            warn(f"could not register top_toolbar_did_init_links: {exc}")
    old_hook = getattr(hooks, "top_toolbar_did_init_append", None)
    if old_hook is not None:
        try:
            old_hook.append(on_init)
            return True
        except Exception as exc:
            warn(f"could not register top_toolbar_did_init_append: {exc}")
    return False


def _register_profile_open_hook(hooks, handler, warn) -> bool:
    """Register ``handler`` for ``profile_did_open`` (fires when a
    collection is opened or switched). Returns True when registered."""
    hook = getattr(hooks, "profile_did_open", None)
    if hook is None:
        return False
    try:
        hook.append(handler)
        return True
    except Exception as exc:
        warn(f"could not register profile_did_open: {exc}")
        return False


def _register_config_action(mw, module: str, fn, warn) -> bool:
    """Register ``fn`` as the add-ons list "Config" button action (Anki's
    setConfigAction API, verified on 26.11). Without this, the Config
    button errors for add-ons that have no config action. Returns True on
    success."""
    try:
        mw.addonManager.setConfigAction(module, fn)
        return True
    except Exception as exc:
        warn(f"could not register config action: {exc}")
        return False


class MistralTutorAddOn:
    """The controller that wires everything together when the add-on loads.
    It is the only class that knows all the others."""

    def __init__(self, mw):
        if ANKI_AVAILABLE and not API_QT_AVAILABLE:
            raise RuntimeError(
                "Mistral Tutor could not load its Qt worker; refusing to run "
                "API calls synchronously on Anki's GUI thread"
            )
        self.mw = mw
        # Diagnostic: visible when Anki is started from a terminal; tells us
        # which Python the add-on actually runs on (matters for vendor/ wheels).
        _warn(f"add-on loaded on Python {sys.version.split()[0]}")
        self._addon_folder = os.path.dirname(os.path.abspath(__file__))
        try:
            self._addon_folder = mw.addonManager.addonFolder(__name__)
        except Exception:
            pass
        for problem in vendor_platform_mismatches(os.path.join(self._addon_folder, "vendor")):
            _warn(f"vendored dependency problem: {problem}")
        # User data (database, secrets.json) lives in the Anki profile
        # folder, not the add-on folder: Anki replaces the add-on folder on
        # update/reinstall, which would destroy chat history, explanations,
        # the source cache and the stored API key. The add-on folder is only
        # a fallback when no profile folder is available.
        self._user_dir = self._addon_folder
        try:
            profile_folder = mw.pm.profileFolder()
            if profile_folder:
                self._user_dir = profile_folder
        except Exception:
            pass
        _migrate_legacy_file(self._addon_folder, self._user_dir, DB_FILENAME, _warn)
        _migrate_legacy_file(self._addon_folder, self._user_dir, SECRETS_FILENAME, _warn)
        self._db_path = os.path.join(self._user_dir, DB_FILENAME)

        # Config. The API key is never part of this config.
        try:
            config_values = mw.addonManager.getConfig(__name__)
        except Exception:
            config_values = None
        self.config = Config(
            values=config_values,
            secrets_path=os.path.join(self._user_dir, SECRETS_FILENAME),
        )

        # Storage (one shared SQLite database in the add-on folder).
        self.history_storage = ChatHistoryStorage(self._db_path)
        self.explain_storage = ExplainStorage(self._db_path)
        self.source_cache = SourceCache(self._db_path)

        # Core logic.
        self.source_index = SourceIndex(self.source_cache)
        self.context_builder = ContextBuilder(
            self.config,
            self.source_index,
            deck_name_resolver=self._deck_name,
        )
        self.worker = MistralWorker(self.config)

        # UI.
        self.panel = SidePanel(
            mw,
            history_storage=self.history_storage,
            on_user_message=_guard(self.on_user_message),
            on_regenerate=_guard(self.on_regenerate),
            on_stop=_guard(self.on_stop),
            on_settings=_guard(self.open_settings),
        )

        # Reviewer state.
        self.side: Side = Side.QUESTION
        self._pending_explain: Optional[Tuple[int, Side]] = None

        self._connect_worker_signals()
        self.register_hooks()
        self.setup_toolbar_and_shortcuts()
        # Add-ons list "Config" button -> our settings dialog (Anki's
        # setConfigAction API). Also ship config.json with the defaults so
        # getConfig()/the Config button have a valid base configuration.
        _register_config_action(self.mw, __name__, _guard(self.open_settings), _warn)
        # First-run setup needs an open collection: mw.col is None while
        # add-ons load (Anki opens the profile afterwards), so defer to
        # profile_did_open. Without that hook, run immediately (the col
        # guard inside on_first_run makes that a safe no-op).
        if not _register_profile_open_hook(gui_hooks, _guard(self.on_first_run), _warn):
            self.on_first_run()
        _warn("initialized OK")

    # -- Anki helpers ---------------------------------------------------------

    def _deck_name(self, card) -> str:
        try:
            return self.mw.col.decks.name(card.did)
        except Exception:
            return ""

    def _current_card(self):
        reviewer = getattr(self.mw, "reviewer", None)
        return getattr(reviewer, "card", None) if reviewer is not None else None

    # -- wiring ---------------------------------------------------------------

    def _connect_worker_signals(self) -> None:
        self.worker.tokenReceived.connect(_guard(self._on_token))
        self.worker.requestFinished.connect(_guard(self._on_request_finished))
        self.worker.errorOccurred.connect(_guard(self._on_error))
        self.worker.retryNotice.connect(_guard(self._on_retry_notice))

    def register_hooks(self) -> None:
        """Subscribe to the reviewer hooks."""
        gui_hooks.reviewer_did_show_question.append(_guard(self.on_show_question))
        gui_hooks.reviewer_did_show_answer.append(_guard(self.on_show_answer))
        gui_hooks.reviewer_will_end.append(_guard(self.on_reviewer_will_end))
        # Fallback for leaving review mode.
        gui_hooks.state_did_change.append(_guard(self._on_state_did_change))

    def setup_toolbar_and_shortcuts(self) -> None:
        """Toolbar Explain button plus Ctrl+Shift+M (toggle panel) and
        Ctrl+Shift+E (Explain), both configurable."""
        # Shortcuts on the main window.
        try:
            self._toggle_shortcut = QShortcut(QKeySequence(self.config.toggle_shortcut), self.mw)
            self._toggle_shortcut.activated.connect(_guard(self.toggle_panel))
            self._explain_shortcut = QShortcut(QKeySequence(self.config.explain_shortcut), self.mw)
            self._explain_shortcut.activated.connect(_guard(self.on_explain))
        except Exception as exc:
            _warn(f"could not register shortcuts: {exc}")

        # Top toolbar button. The hook API changed in Anki 26.11:
        # - 26.11+: top_toolbar_did_init_links(links, toolbar), with links
        #   built by toolbar.create_link(cmd, label, func, tip, id)
        # - older: top_toolbar_did_init_append(toolbar) + add_button(...)
        # Register whichever exists; if neither does, the shortcuts and
        # panel settings button still work.
        if not _register_toolbar_hook(
            gui_hooks, _guard(self._on_top_toolbar_links), _guard(self._on_top_toolbar_init), _warn
        ):
            _warn(
                "no supported top-toolbar hook found; "
                "use Ctrl+Shift+E or the panel settings button"
            )

    def _on_top_toolbar_links(self, links, toolbar) -> None:
        """Anki 26.11+ hook: append an HTML link built by create_link()."""
        try:
            links.append(_make_explain_link(toolbar, self.on_explain))
        except Exception as exc:
            _warn(f"could not add toolbar link: {exc}; use Ctrl+Shift+E")

    def _on_top_toolbar_init(self, toolbar) -> None:
        """Pre-26.11 hook: toolbar.add_button(...) (signature has varied)."""
        try:
            toolbar.add_button(
                icon=None,
                label="Explain",
                tip="Explain this card with Mistral Tutor (Ctrl+Shift+E)",
                cmd=lambda tb=toolbar: self.on_explain(),
                id="mistral_tutor_explain",
            )
            return
        except Exception:
            pass
        try:
            toolbar.add_button(None, "Explain", "Explain this card", self.on_explain, "mistral_tutor_explain")
        except Exception as exc:
            _warn(f"could not add toolbar button: {exc}; use Ctrl+Shift+E")

    # -- reviewer hooks ---------------------------------------------------------

    def on_show_question(self, card) -> None:
        self.side = Side.QUESTION
        self.panel.load_conversation(card.id, Side.QUESTION.value)

    def on_show_answer(self, card) -> None:
        self.side = Side.ANSWER
        self.panel.load_conversation(card.id, Side.ANSWER.value)

    def on_reviewer_will_end(self) -> None:
        self.panel.set_idle()

    def _on_state_did_change(self, new_state, old_state) -> None:
        # Anki 26.11 passes MainWindowState as a plain string (a Literal such
        # as "review"). Older/duck-typed callers may pass an object instead;
        # support both so entering review never disables the composer.
        state_name = (
            new_state
            if isinstance(new_state, str)
            else getattr(new_state, "state", None) or getattr(new_state, "name", "")
        )
        if state_name != "review":
            self.panel.set_idle()

    # -- panel / toolbar actions ------------------------------------------------

    def toggle_panel(self) -> None:
        self.panel.toggle()

    def on_stop(self) -> None:
        self.worker.cancel()

    def open_settings(self) -> bool:
        """Open the settings dialog. Returns True when settings were saved.
        Also registered as the add-ons list Config button action."""
        def _save(values) -> None:
            try:
                self.mw.addonManager.writeConfig(__name__, values)
            except Exception as exc:
                _warn(f"could not save config: {exc}")

        dialog = SettingsDialog(self.mw, self.config, on_save=_save)
        return bool(dialog.exec())

    # -- chat flow ----------------------------------------------------------------

    def on_user_message(self, text: str) -> None:
        card = self._current_card()
        if card is None:
            self.panel.set_status("No card under review.")
            return
        # Load history BEFORE appending the new message so it is not
        # replayed twice; the new message goes in as the final user turn.
        history = self.history_storage.load(card.id, self.config.max_history_turns)
        self.history_storage.append(card.id, ChatMessage(role="user", content=text))
        self.panel.set_status("Indexing sources and contacting Mistral…")
        # Only Anki object access stays on the GUI thread. The worker
        # evaluates this callable for source indexing, rendering and HTTP.
        snapshot = self.context_builder.snapshot_card(card, self.side)
        self.worker.start_request(
            context_block_text=lambda: self.context_builder.build_from_snapshot(
                snapshot, question_text=text
            ).render(),
            history=history,
            user_message=text,
            mode=RequestMode.CHAT,
        )

    # -- Explain flow --------------------------------------------------------------

    def on_explain(self) -> None:
        """Open the panel immediately, then run Explain after a UI yield."""
        self.panel.expand()
        _after_ui_update(self._on_explain_after_open)

    def _on_explain_after_open(self) -> None:
        """Storage check first, fixed request only on a miss."""
        card = self._current_card()
        if card is None:
            self.panel.set_status("No card under review.")
            return
        side = self.side
        stored = self.explain_storage.get(card.id, side.value)
        if stored is not None:
            # Served locally; no API call at all.
            self.panel.show_explanation(side.value, stored.text)
            return
        self._start_explain_request(card, side)

    def on_regenerate(self) -> None:
        """Open immediately, then force a fresh explanation after a UI yield."""
        self.panel.expand()
        _after_ui_update(self._on_regenerate_after_open)

    def _on_regenerate_after_open(self) -> None:
        card = self._current_card()
        if card is None:
            self.panel.set_status("No card under review.")
            return
        self._start_explain_request(card, self.side)

    def _start_explain_request(self, card, side: Side) -> None:
        request_text = (
            EXPLAIN_REQUEST_QUESTION if side is Side.QUESTION else EXPLAIN_REQUEST_ANSWER
        )
        self._pending_explain = (card.id, side)
        # Show the assistant placeholder before source indexing and other
        # request preparation; slow context work must not precede visible UI.
        self.panel.begin_explanation_stream(side.value)
        self.panel.set_status("Generating explanation…")
        snapshot = self.context_builder.snapshot_card(card, side)
        self.worker.start_request(
            context_block_text=lambda: self.context_builder.build_from_snapshot(
                snapshot, question_text=request_text
            ).render(),
            history=[],
            user_message=request_text,
            mode=RequestMode.EXPLAIN,
        )

    # -- worker signal handlers ----------------------------------------------------

    def _on_token(self, chunk: str) -> None:
        if self.worker.last_mode is RequestMode.EXPLAIN:
            self.panel.append_explanation_token(chunk)
        else:
            self.panel.append_token(chunk)

    def _on_request_finished(self, full_text: str) -> None:
        mode = self.worker.last_mode
        if mode is RequestMode.EXPLAIN:
            pending = self._pending_explain
            self._pending_explain = None
            if pending is not None and full_text.strip():
                card_id, side = pending
                # Generated once, then stored; later presses are served
                # locally. Regenerate overwrites via put(). The streamed
                # tokens are already in the normal chat message, so finishing
                # must not append the full text a second time.
                self.explain_storage.put(card_id, side.value, full_text)
            self.panel.finish_streaming()
            return
        # CHAT: persist the assistant reply next to the stored user message.
        card = self._current_card()
        if card is not None and full_text.strip():
            self.history_storage.append(card.id, ChatMessage(role="assistant", content=full_text))
        self.panel.finish_streaming()

    def _on_error(self, message: str) -> None:
        self._pending_explain = None
        self.panel.finish_streaming()
        self.panel.set_status(message)
        # Also log to the console: the panel may be closed, and silent
        # failures are hard to debug. Messages are already redacted of the
        # API key by the worker.
        _warn(message)

    def _on_retry_notice(self, attempt: int) -> None:
        self.panel.set_status(
            f"Mistral rate limit hit; retrying (attempt {attempt})…"
        )

    # -- first run --------------------------------------------------------------------

    def on_first_run(self) -> None:
        """Create the dedicated "Mistral Tutor Basic" template note type
        (Front, Back, Sources). No existing note type is modified.

        Deferred to profile_did_open because mw.col is None while add-ons
        load; idempotent, so safe to run on every profile open/switch."""
        col = getattr(self.mw, "col", None)
        if col is None:
            return  # no collection open yet; profile_did_open will call us
        try:
            models = col.models
            if models.by_name(NOTE_TYPE_NAME) is not None:
                return
            note_type = models.new(NOTE_TYPE_NAME)
            for field_name in NOTE_TYPE_FIELDS:
                new_field = getattr(models, "new_field", None) or getattr(models, "newField")
                models.add_field(note_type, new_field(field_name))
            new_template = getattr(models, "new_template", None) or getattr(models, "newTemplate")
            template = new_template("Card 1")
            template["qfmt"] = "{{Front}}"
            template["afmt"] = "{{FrontSide}}\n\n<hr id=answer>\n\n{{Back}}"
            models.add_template(note_type, template)
            add = getattr(models, "add_dict", None) or getattr(models, "add")
            add(note_type)
        except Exception as exc:
            _warn(f"could not create note type: {exc}")


_addon: Optional[MistralTutorAddOn] = None


if ANKI_AVAILABLE:
    try:
        _addon = MistralTutorAddOn(mw)
    except Exception:
        # Never fail silently at load: Anki shows a dialog, and we also
        # print the full traceback so it can be copied from the terminal.
        _warn("add-on failed to load:\n" + traceback.format_exc())
        _addon = None
