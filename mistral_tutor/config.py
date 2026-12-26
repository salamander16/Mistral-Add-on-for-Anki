"""Add-on configuration and settings dialog.

API key resolution order:
1. OS keychain via the Python ``keyring`` package (where the settings
   dialog saves it),
2. the ``MISTRAL_API_KEY`` environment variable (fallback),
3. a gitignored ``secrets.json`` in the Anki profile folder, chmod 600
   on POSIX (last resort).

The key is never stored in the add-on config, never written to the
repository, never logged, and never displayed in the dialog. ``Config`` is
injectable (keyring backend, environment, secrets path) so the resolution
order is unit-testable without Anki and without a real keychain.
"""

from __future__ import annotations

import fnmatch
import json
import os
import stat
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

KEYRING_SERVICE = "mistral-tutor"
KEYRING_USERNAME = "api_key"
ENV_VAR = "MISTRAL_API_KEY"
SECRETS_FILENAME = "secrets.json"

DEFAULT_CONFIG: Dict[str, object] = {
    "model": "mistral-small-latest",
    "temperature": 0.3,
    # Empty by default: each user maps their own decks to their own folders.
    "deck_sources": {},
    "note_source_field": "Sources",
    "max_source_tokens": 6000,
    "max_history_turns": 6,
    "toggle_shortcut": "Ctrl+Shift+M",
    "explain_shortcut": "Ctrl+Shift+E",
    "send_card_on_grade_help": True,
    # Empty means "use the built-in generic system prompt" (api.SYSTEM_PROMPT).
    "system_prompt": "",
}


@dataclass
class ApiKeySource:
    """A resolved API key plus where it came from.

    ``repr`` never shows the key itself, so accidental logging of this
    object cannot leak the key.
    """

    key: str
    source: str  # "keychain" | "environment" | "secrets.json"

    def __repr__(self) -> str:  # noqa: D105 - intentional masking
        return f"ApiKeySource(source={self.source!r}, key=***masked***)"


class _LazyKeyring:
    """Imports ``keyring`` on first use; stays unavailable (None backend)
    when the package or an OS keychain backend is missing."""

    def __init__(self) -> None:
        self._module = None
        self._tried = False

    def _get_module(self):
        if not self._tried:
            self._tried = True
            try:
                import keyring  # type: ignore

                self._module = keyring
            except Exception:
                self._module = None
        return self._module

    def get_password(self, service: str, username: str) -> Optional[str]:
        module = self._get_module()
        if module is None:
            return None
        try:
            return module.get_password(service, username)
        except Exception:
            return None

    def set_password(self, service: str, username: str, password: str) -> None:
        module = self._get_module()
        if module is None:
            raise RuntimeError("keyring package is not available")
        module.set_password(service, username, password)


class Config:
    """Add-on config, mirroring the shipped config.json one-to-one."""

    def __init__(
        self,
        values: Optional[Dict[str, object]] = None,
        keyring_backend=None,
        secrets_path: Optional[str] = None,
        environ: Optional[Dict[str, str]] = None,
    ):
        merged = dict(DEFAULT_CONFIG)
        if values:
            merged.update(values)
        self._values = merged

        self.model = str(merged["model"])
        self.temperature = float(merged["temperature"])
        self.deck_sources = dict(merged["deck_sources"] or {})
        self.note_source_field = str(merged["note_source_field"])
        self.max_source_tokens = int(merged["max_source_tokens"])
        self.max_history_turns = int(merged["max_history_turns"])
        self.toggle_shortcut = str(merged["toggle_shortcut"])
        self.explain_shortcut = str(merged["explain_shortcut"])
        self.send_card_on_grade_help = bool(merged["send_card_on_grade_help"])
        self.system_prompt = str(merged["system_prompt"] or "")

        self._keyring = keyring_backend if keyring_backend is not None else _LazyKeyring()
        # Default keeps standalone/test use self-contained; inside Anki the
        # entry point passes the profile folder explicitly (add-on updates
        # must never wipe the stored key).
        self._secrets_path = secrets_path or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), SECRETS_FILENAME
        )
        self._environ = environ if environ is not None else os.environ

    # -- persistence ---------------------------------------------------------

    def to_dict(self) -> Dict[str, object]:
        """Config as a plain dict for ``mw.addonManager.writeConfig``.
        Never contains the API key."""
        return {
            "model": self.model,
            "temperature": self.temperature,
            "deck_sources": dict(self.deck_sources),
            "note_source_field": self.note_source_field,
            "max_source_tokens": self.max_source_tokens,
            "max_history_turns": self.max_history_turns,
            "toggle_shortcut": self.toggle_shortcut,
            "explain_shortcut": self.explain_shortcut,
            "send_card_on_grade_help": self.send_card_on_grade_help,
            "system_prompt": self.system_prompt,
        }

    def update(self, values: Dict[str, object]) -> None:
        """Apply edited values (from the settings dialog) to this object."""
        merged = self.to_dict()
        merged.update(values)
        fresh = Config(values=merged, keyring_backend=self._keyring,
                       secrets_path=self._secrets_path, environ=self._environ)
        self.__dict__.update(fresh.__dict__)

    # -- API key ----------------------------------------------------------------

    def resolve_api_key(self) -> Optional[ApiKeySource]:
        """Resolve the API key in order: keychain, environment,
        secrets.json. Returns None when no key is found anywhere."""
        try:
            key = self._keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
        except Exception:
            # No OS keychain backend available (e.g. headless setups):
            # fall through to the next source.
            key = None
        if key:
            return ApiKeySource(key=key, source="keychain")

        key = self._environ.get(ENV_VAR)
        if key:
            return ApiKeySource(key=key, source="environment")

        key = self._read_secrets_file()
        if key:
            return ApiKeySource(key=key, source=SECRETS_FILENAME)

        return None

    def get_api_key(self) -> Optional[str]:
        """Convenience accessor returning only the key (for the worker)."""
        resolved = self.resolve_api_key()
        return resolved.key if resolved else None

    def set_api_key(self, key: str) -> Optional[str]:
        """Store the API key. Primary path: OS keychain via keyring.
        Fallback: gitignored secrets.json with chmod 600 when no keychain
        backend is available. Returns the storage source used, or None on
        failure. The key is never written to the add-on config."""
        key = (key or "").strip()
        if not key:
            return None
        try:
            self._keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, key)
            return "keychain"
        except Exception:
            pass
        try:
            self._write_secrets_file(key)
            return SECRETS_FILENAME
        except OSError:
            return None

    def api_key_status(self) -> str:
        """Human-readable status for the settings dialog: whether a key was
        found and from which source. Never includes the key itself."""
        resolved = self.resolve_api_key()
        if resolved is None:
            return "No API key found. Paste a key below and press Save."
        return f"API key found (source: {resolved.source})."

    def _read_secrets_file(self) -> Optional[str]:
        if not os.path.isfile(self._secrets_path):
            return None
        try:
            with open(self._secrets_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        key = data.get("mistral_api_key") or data.get("api_key")
        return str(key) if key else None

    def _write_secrets_file(self, key: str) -> None:
        with open(self._secrets_path, "w", encoding="utf-8") as handle:
            json.dump({"mistral_api_key": key}, handle)
        if os.name == "posix":
            # chmod 600 (owner read/write only). Windows has no POSIX mode
            # bits — access there is governed by ACLs — so there is nothing
            # meaningful to set and os.chmod would only toggle read-only.
            os.chmod(self._secrets_path, stat.S_IRUSR | stat.S_IWUSR)

    # -- deck folder mapping ----------------------------------------------------

    def resolve_deck_folder(self, deck_path: str) -> Optional[str]:
        """Map a deck path to its course-material folder.

        Walks up the deck hierarchy from the card's own deck, so the
        nearest mapped ancestor wins: with mappings for both ``"Biology"``
        and ``"Biology::Week 3"``, a card in ``"Biology::Week 3::Neurons"``
        uses the Week 3 folder, while a card in ``"Biology::Week 1"`` falls
        back to the Biology folder. At each level an exact deck-name match
        is tried first, then fnmatch wildcards (``"History*"``) against that
        level's name (the legacy mechanism, still supported). Returns the
        expanded folder, or None when no ancestor is mapped.
        """
        if not deck_path:
            return None
        patterns = [
            (pattern.strip(), folder)
            for pattern, folder in self.deck_sources.items()
            if pattern.strip()
        ]
        current = deck_path.strip()
        while current:
            # Exact deck-name match wins at each level.
            for pattern, folder in patterns:
                if current == pattern:
                    return os.path.normpath(os.path.expanduser(str(folder)))
            # Then wildcards at this level.
            for pattern, folder in patterns:
                if fnmatch.fnmatch(current, pattern):
                    return os.path.normpath(os.path.expanduser(str(folder)))
            if "::" not in current:
                break
            current = current.rsplit("::", 1)[0].strip()
        return None


# ---------------------------------------------------------------------------
# Settings dialog (Qt / Anki only; guarded so this module imports anywhere)
# ---------------------------------------------------------------------------

try:
    from aqt.qt import (
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QDoubleSpinBox,
        QFileDialog,
        QFormLayout,
        QHBoxLayout,
        QLineEdit,
        QListWidget,
        QListWidgetItem,
        QPlainTextEdit,
        QPushButton,
        QSpinBox,
        QVBoxLayout,
        QLabel,
    )

    QT_AVAILABLE = True
except ImportError:  # pragma: no cover - outside Anki
    QT_AVAILABLE = False


if QT_AVAILABLE:

    class _DeckSourceDialog(QDialog):
        """Pick a deck and a source folder on disk (one deck_sources entry).

        The deck combo is editable and pre-filled with the collection's deck
        names, so both existing decks and new deck paths work; the folder is
        chosen with the OS folder picker.
        """

        def __init__(self, mw, parent=None):
            super().__init__(parent)
            self.mw = mw
            self.setWindowTitle("Add deck source directory")
            layout = QVBoxLayout(self)
            form = QFormLayout()

            self.deck_combo = QComboBox()
            self.deck_combo.setEditable(True)
            for name in self._deck_names():
                self.deck_combo.addItem(name)
            form.addRow("Deck", self.deck_combo)

            self.folder_edit = QLineEdit()
            self.folder_edit.setPlaceholderText("Folder on disk with course material")
            browse_button = QPushButton("Browse…")
            browse_button.clicked.connect(self._on_browse)
            folder_row = QHBoxLayout()
            folder_row.addWidget(self.folder_edit)
            folder_row.addWidget(browse_button)
            form.addRow("Source folder", folder_row)

            layout.addLayout(form)
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok
                | QDialogButtonBox.StandardButton.Cancel
            )
            buttons.accepted.connect(self.accept)
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)

        def _deck_names(self) -> List[str]:
            try:
                return list(self.mw.col.decks.all_names())
            except Exception:
                return []

        def _on_browse(self) -> None:
            folder = QFileDialog.getExistingDirectory(
                self, "Choose source folder", self.folder_edit.text()
            )
            if folder:
                self.folder_edit.setText(folder)

        def deck_path(self) -> str:
            return self.deck_combo.currentText().strip()

        def folder_path(self) -> str:
            return self.folder_edit.text().strip()


    class SettingsDialog(QDialog):
        """Settings editor with masked API-key entry.

        The key is entered once via a masked input and saved to the OS
        keychain; afterwards the dialog only reports *whether* a key was
        found and from which source, never the key itself.
        """

        def __init__(self, mw, config: Config, on_save: Callable[[Dict[str, object]], None]):
            super().__init__(mw)
            self.mw = mw
            self.config = config
            self._on_save = on_save
            self.setWindowTitle("Mistral Tutor settings")
            self._build()

        def _build(self) -> None:
            layout = QVBoxLayout(self)
            form = QFormLayout()

            self.model_edit = QLineEdit(self.config.model)
            form.addRow("Model", self.model_edit)

            self.temperature_spin = QDoubleSpinBox()
            self.temperature_spin.setRange(0.0, 2.0)
            self.temperature_spin.setSingleStep(0.1)
            self.temperature_spin.setValue(self.config.temperature)
            form.addRow("Temperature", self.temperature_spin)

            # Deck sources: an easy list UI (add/remove per deck) plus the
            # JSON text as the advanced editor. The JSON text is the source
            # of truth on save; the list buttons rewrite it.
            self.deck_sources_edit = QPlainTextEdit(
                json.dumps(self.config.deck_sources, indent=2)
            )
            self.deck_list = QListWidget()
            self._refresh_deck_list()
            form.addRow("Deck sources", self.deck_list)

            deck_buttons = QHBoxLayout()
            self.add_deck_button = QPushButton("Add source directory…")
            self.add_deck_button.clicked.connect(self._on_add_deck_source)
            self.remove_deck_button = QPushButton("Remove selected")
            self.remove_deck_button.clicked.connect(self._on_remove_deck_source)
            deck_buttons.addWidget(self.add_deck_button)
            deck_buttons.addWidget(self.remove_deck_button)
            form.addRow("", deck_buttons)

            form.addRow("Advanced: deck sources (JSON)", self.deck_sources_edit)

            self.note_field_edit = QLineEdit(self.config.note_source_field)
            form.addRow("Note source field", self.note_field_edit)

            self.max_source_tokens_spin = QSpinBox()
            self.max_source_tokens_spin.setRange(0, 100000)
            self.max_source_tokens_spin.setValue(self.config.max_source_tokens)
            form.addRow("Max source tokens", self.max_source_tokens_spin)

            self.max_history_turns_spin = QSpinBox()
            self.max_history_turns_spin.setRange(0, 100)
            self.max_history_turns_spin.setValue(self.config.max_history_turns)
            form.addRow("Max history turns", self.max_history_turns_spin)

            self.toggle_shortcut_edit = QLineEdit(self.config.toggle_shortcut)
            form.addRow("Toggle panel shortcut", self.toggle_shortcut_edit)

            self.explain_shortcut_edit = QLineEdit(self.config.explain_shortcut)
            form.addRow("Explain shortcut", self.explain_shortcut_edit)

            self.system_prompt_edit = QPlainTextEdit(self.config.system_prompt)
            self.system_prompt_edit.setPlaceholderText(
                "Optional: override the built-in system prompt (empty = default)"
            )
            form.addRow("System prompt (optional)", self.system_prompt_edit)

            layout.addLayout(form)

            # API key: masked input, saved to the OS keychain on demand.
            key_row = QFormLayout()
            self.api_key_edit = QLineEdit()
            self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.api_key_edit.setPlaceholderText("Paste Mistral API key (input is masked)")
            key_row.addRow("API key", self.api_key_edit)
            layout.addLayout(key_row)

            self.save_key_button = QPushButton("Save key to OS keychain")
            self.save_key_button.clicked.connect(self._on_save_key_clicked)
            layout.addWidget(self.save_key_button)

            self.key_status_label = QLabel(self.config.api_key_status())
            layout.addWidget(self.key_status_label)

            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Save
                | QDialogButtonBox.StandardButton.Cancel
            )
            buttons.accepted.connect(self._on_accept)
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)

        def _deck_mapping_from_json(self) -> Dict[str, str]:
            """Current mappings as a dict, parsed from the JSON text box.

            Falls back to the loaded config when the text is not valid JSON
            (the save handler validates and reports that case)."""
            try:
                data = json.loads(self.deck_sources_edit.toPlainText() or "{}")
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items()}
            except ValueError:
                pass
            return dict(self.config.deck_sources)

        def _refresh_deck_list(self) -> None:
            """Rebuild the deck list from the current JSON mappings."""
            self.deck_list.clear()
            for deck, folder in self._deck_mapping_from_json().items():
                QListWidgetItem(f"{deck}  →  {folder}", self.deck_list)

        def _on_add_deck_source(self) -> None:
            dialog = _DeckSourceDialog(self.mw, self)
            if not dialog.exec():
                return
            deck, folder = dialog.deck_path(), dialog.folder_path()
            if not deck or not folder:
                return
            mapping = self._deck_mapping_from_json()
            mapping[deck] = folder
            self.deck_sources_edit.setPlainText(json.dumps(mapping, indent=2))
            self._refresh_deck_list()

        def _on_remove_deck_source(self) -> None:
            row = self.deck_list.currentRow()
            mapping = self._deck_mapping_from_json()
            if row < 0 or row >= len(mapping):
                return
            del mapping[list(mapping.keys())[row]]
            self.deck_sources_edit.setPlainText(json.dumps(mapping, indent=2))
            self._refresh_deck_list()

        def _on_save_key_clicked(self) -> None:
            key = self.api_key_edit.text()
            source = self.config.set_api_key(key)
            self.api_key_edit.clear()
            if source is None:
                self.key_status_label.setText("Could not store the API key.")
            else:
                self.key_status_label.setText(
                    f"API key saved (source: {source}). " + self.config.api_key_status()
                )

        def _on_accept(self) -> None:
            try:
                deck_sources = json.loads(self.deck_sources_edit.toPlainText() or "{}")
                if not isinstance(deck_sources, dict):
                    raise ValueError("deck sources must be a JSON object")
            except ValueError:
                self.key_status_label.setText("Deck sources is not valid JSON.")
                return
            values = {
                "model": self.model_edit.text().strip() or "mistral-small-latest",
                "temperature": self.temperature_spin.value(),
                "deck_sources": deck_sources,
                "note_source_field": self.note_field_edit.text().strip() or "Sources",
                "max_source_tokens": self.max_source_tokens_spin.value(),
                "max_history_turns": self.max_history_turns_spin.value(),
                "toggle_shortcut": self.toggle_shortcut_edit.text().strip(),
                "explain_shortcut": self.explain_shortcut_edit.text().strip(),
                "system_prompt": self.system_prompt_edit.toPlainText().strip(),
            }
            self.config.update(values)
            self._on_save(self.config.to_dict())
            self.accept()

        def show(self) -> None:  # noqa: D102
            self.key_status_label.setText(self.config.api_key_status())
            super().show()

else:

    class SettingsDialog:  # type: ignore[no-redef]
        """Placeholder when Qt is unavailable (outside Anki)."""

        def __init__(self, *args, **kwargs):
            raise RuntimeError("SettingsDialog requires the Anki runtime (aqt)")
