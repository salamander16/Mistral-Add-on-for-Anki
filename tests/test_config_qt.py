"""Tests for the Qt settings dialog, run against the fake aqt/Qt stubs.

Loads a fresh copy of config.py bound to the fake Qt modules so the real
``SettingsDialog`` / ``_DeckSourceDialog`` classes are exercised outside Anki.
The real ``mistral_tutor.config`` module is never mutated.
"""

import json

import pytest

import qt_stubs
from qt_stubs import FakeMainWindow, FakeQFileDialog


@pytest.fixture(scope="module")
def config_qt():
    return qt_stubs.load_with_fake_qt("config.py", "mistral_tutor._config_qt_test")


@pytest.fixture
def mw():
    return FakeMainWindow()


@pytest.fixture
def make_dialog(config_qt, mw, make_config):
    """Build a SettingsDialog over an isolated Config; returns (dialog, saved)."""
    def factory(values=None, mw_obj=None):
        cfg = make_config(values=values)
        saved = []
        dialog = config_qt.SettingsDialog(
            mw_obj or mw, cfg, on_save=lambda d: saved.append(d)
        )
        return dialog, cfg, saved

    return factory


# ---------------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------------


def test_dialog_builds_all_widgets(config_qt, make_dialog):
    dialog, cfg, _ = make_dialog()
    assert config_qt.QT_AVAILABLE is True
    assert dialog._window_title == "Mistral Tutor settings"
    assert dialog.model_edit.text() == cfg.model
    assert dialog.temperature_spin.value() == cfg.temperature
    assert dialog.note_field_edit.text() == cfg.note_source_field
    assert dialog.max_source_tokens_spin.value() == cfg.max_source_tokens
    assert dialog.max_history_turns_spin.value() == cfg.max_history_turns
    assert dialog.toggle_shortcut_edit.text() == cfg.toggle_shortcut
    assert dialog.explain_shortcut_edit.text() == cfg.explain_shortcut
    # API key input is masked and empty; status label never shows the key.
    assert dialog.api_key_edit._echo_mode == qt_stubs.FakeQLineEdit.EchoMode.Password
    assert dialog.api_key_edit.text() == ""
    assert "API key" in dialog.key_status_label.text()


def test_dialog_deck_list_reflects_config(config_qt, make_dialog):
    dialog, _, _ = make_dialog(values={"deck_sources": {"Biology": "/tmp/bio"}})
    assert dialog.deck_list.count() == 1
    assert "Biology" in dialog.deck_list.item(0).text()
    assert "/tmp/bio" in dialog.deck_list.item(0).text()


# ---------------------------------------------------------------------------
# _deck_mapping_from_json
# ---------------------------------------------------------------------------


def test_deck_mapping_from_valid_json(config_qt, make_dialog):
    dialog, _, _ = make_dialog()
    dialog.deck_sources_edit.setPlainText('{"A": "1", "B": 2}')
    assert dialog._deck_mapping_from_json() == {"A": "1", "B": "2"}


def test_deck_mapping_falls_back_on_invalid_json(config_qt, make_dialog):
    dialog, cfg, _ = make_dialog(values={"deck_sources": {"Keep": "/x"}})
    dialog.deck_sources_edit.setPlainText("not json {")
    assert dialog._deck_mapping_from_json() == {"Keep": "/x"}


def test_deck_mapping_falls_back_on_non_dict_json(config_qt, make_dialog):
    dialog, cfg, _ = make_dialog(values={"deck_sources": {"Keep": "/x"}})
    dialog.deck_sources_edit.setPlainText("[1, 2, 3]")  # valid JSON, not an object
    assert dialog._deck_mapping_from_json() == {"Keep": "/x"}


# ---------------------------------------------------------------------------
# Add / remove deck source
# ---------------------------------------------------------------------------


class _FakeDeckSourceDialog:
    """Stand-in for _DeckSourceDialog with a scripted result."""

    next_result = (True, "Deck", "/folder")

    def __init__(self, mw, parent=None):
        pass

    def exec(self):
        return self.next_result[0]

    def deck_path(self):
        return self.next_result[1]

    def folder_path(self):
        return self.next_result[2]


def test_add_deck_source_updates_json_and_list(config_qt, make_dialog, monkeypatch):
    monkeypatch.setattr(config_qt, "_DeckSourceDialog", _FakeDeckSourceDialog)
    _FakeDeckSourceDialog.next_result = (True, "Biology::Week 3", "/course/week3")
    dialog, _, _ = make_dialog()

    dialog._on_add_deck_source()

    mapping = json.loads(dialog.deck_sources_edit.toPlainText())
    assert mapping == {"Biology::Week 3": "/course/week3"}
    assert dialog.deck_list.count() == 1


def test_add_deck_source_cancelled_or_empty_is_noop(config_qt, make_dialog, monkeypatch):
    monkeypatch.setattr(config_qt, "_DeckSourceDialog", _FakeDeckSourceDialog)
    dialog, _, _ = make_dialog()
    before = dialog.deck_sources_edit.toPlainText()

    _FakeDeckSourceDialog.next_result = (False, "Deck", "/folder")  # cancelled
    dialog._on_add_deck_source()
    assert dialog.deck_sources_edit.toPlainText() == before

    _FakeDeckSourceDialog.next_result = (True, "", "/folder")  # empty deck
    dialog._on_add_deck_source()
    assert dialog.deck_sources_edit.toPlainText() == before

    _FakeDeckSourceDialog.next_result = (True, "Deck", "")  # empty folder
    dialog._on_add_deck_source()
    assert dialog.deck_sources_edit.toPlainText() == before


def test_remove_deck_source_removes_selected_row(config_qt, make_dialog):
    dialog, _, _ = make_dialog(
        values={"deck_sources": {"A": "/a", "B": "/b"}}
    )
    assert dialog.deck_list.count() == 2
    dialog.deck_list.setCurrentRow(0)

    dialog._on_remove_deck_source()

    mapping = json.loads(dialog.deck_sources_edit.toPlainText())
    assert list(mapping.keys()) == ["B"]
    assert dialog.deck_list.count() == 1


def test_remove_deck_source_no_selection_is_noop(config_qt, make_dialog):
    dialog, _, _ = make_dialog(values={"deck_sources": {"A": "/a"}})
    dialog.deck_list.setCurrentRow(-1)
    before = dialog.deck_sources_edit.toPlainText()
    dialog._on_remove_deck_source()
    assert dialog.deck_sources_edit.toPlainText() == before


# ---------------------------------------------------------------------------
# API key saving
# ---------------------------------------------------------------------------


def test_save_key_clicked_stores_and_clears_input(config_qt, make_dialog):
    dialog, cfg, _ = make_dialog()
    dialog.api_key_edit.setText("fake-key-123")

    dialog._on_save_key_clicked()

    assert dialog.api_key_edit.text() == ""  # input cleared after save
    assert cfg.get_api_key() == "fake-key-123"
    assert "saved" in dialog.key_status_label.text().lower()


def test_save_key_clicked_reports_failure(config_qt, make_dialog, tmp_path):
    # A Config whose keyring fails AND whose secrets path is unwritable.
    from fakes import FakeKeyring
    from mistral_tutor.config import Config

    cfg = Config(
        values=None,
        keyring_backend=FakeKeyring(fail=True),
        secrets_path=str(tmp_path / "no" / "such" / "dir" / "secrets.json"),
        environ={},
    )
    saved = []
    dialog = config_qt.SettingsDialog(FakeMainWindow(), cfg, on_save=saved.append)
    dialog.api_key_edit.setText("fake-key-123")

    dialog._on_save_key_clicked()

    assert "could not" in dialog.key_status_label.text().lower()


# ---------------------------------------------------------------------------
# Accept / save
# ---------------------------------------------------------------------------


def test_on_accept_saves_values_and_closes(config_qt, make_dialog):
    dialog, cfg, saved = make_dialog()
    dialog.model_edit.setText("mistral-large-latest")
    dialog.temperature_spin.setValue(0.7)
    dialog.deck_sources_edit.setPlainText('{"D": "/d"}')
    dialog.note_field_edit.setText("Sources")
    dialog.max_source_tokens_spin.setValue(4000)
    dialog.max_history_turns_spin.setValue(3)
    dialog.toggle_shortcut_edit.setText("Ctrl+Shift+M")
    dialog.explain_shortcut_edit.setText("Ctrl+Shift+E")
    dialog.system_prompt_edit.setPlainText("Be terse.")

    dialog._on_accept()

    assert dialog._accepted is True
    assert len(saved) == 1
    assert cfg.model == "mistral-large-latest"
    assert cfg.temperature == 0.7
    assert cfg.deck_sources == {"D": "/d"}
    assert cfg.max_source_tokens == 4000
    assert cfg.max_history_turns == 3
    assert cfg.system_prompt == "Be terse."
    assert saved[0]["model"] == "mistral-large-latest"


def test_on_accept_rejects_invalid_deck_sources_json(config_qt, make_dialog):
    dialog, cfg, saved = make_dialog()
    dialog.deck_sources_edit.setPlainText("{invalid")

    dialog._on_accept()

    assert dialog._accepted is False
    assert saved == []
    assert "not valid JSON" in dialog.key_status_label.text()


def test_on_accept_rejects_non_dict_deck_sources(config_qt, make_dialog):
    dialog, cfg, saved = make_dialog()
    dialog.deck_sources_edit.setPlainText('["a", "b"]')

    dialog._on_accept()

    assert dialog._accepted is False
    assert saved == []


def test_on_accept_defaults_empty_model_and_field(config_qt, make_dialog):
    dialog, cfg, _ = make_dialog()
    dialog.model_edit.setText("   ")
    dialog.note_field_edit.setText("")

    dialog._on_accept()

    assert cfg.model == "mistral-small-latest"
    assert cfg.note_source_field == "Sources"


def test_show_refreshes_key_status(config_qt, make_dialog):
    dialog, cfg, _ = make_dialog()
    dialog.key_status_label.setText("stale")
    dialog.show()
    assert dialog.isVisible() is True
    assert dialog.key_status_label.text() == cfg.api_key_status()


# ---------------------------------------------------------------------------
# _DeckSourceDialog
# ---------------------------------------------------------------------------


class _FakeDecks:
    def __init__(self, names, fail=False):
        self._names = names
        self._fail = fail

    def all_names(self):
        if self._fail:
            raise RuntimeError("no collection")
        return self._names


class _FakeCol:
    def __init__(self, decks):
        self.decks = decks


def test_deck_source_dialog_populates_deck_names(config_qt, mw):
    mw.col = _FakeCol(_FakeDecks(["A", "B::C"]))
    dialog = config_qt._DeckSourceDialog(mw)
    assert dialog._window_title == "Add deck source directory"
    assert dialog.deck_combo._items == ["A", "B::C"]
    assert dialog.deck_combo._editable is True


def test_deck_source_dialog_deck_names_empty_on_error(config_qt, mw):
    mw.col = _FakeCol(_FakeDecks([], fail=True))
    dialog = config_qt._DeckSourceDialog(mw)
    assert dialog.deck_combo._items == []


def test_deck_source_dialog_paths_are_stripped(config_qt, mw):
    mw.col = _FakeCol(_FakeDecks(["A"]))
    dialog = config_qt._DeckSourceDialog(mw)
    dialog.deck_combo.setCurrentText("  Deck X  ")
    dialog.folder_edit.setText("  /folder  ")
    assert dialog.deck_path() == "Deck X"
    assert dialog.folder_path() == "/folder"


def test_deck_source_dialog_browse_sets_folder(config_qt, mw):
    mw.col = _FakeCol(_FakeDecks(["A"]))
    dialog = config_qt._DeckSourceDialog(mw)
    FakeQFileDialog.next_folder = "/picked/folder"
    dialog._on_browse()
    assert dialog.folder_edit.text() == "/picked/folder"

    FakeQFileDialog.next_folder = ""  # cancelled picker: no change
    dialog.folder_edit.setText("/keep")
    dialog._on_browse()
    assert dialog.folder_edit.text() == "/keep"
