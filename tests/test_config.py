"""Tests for config.py: defaults, deck folder mapping, and the API key
resolution order. All keys here are fake."""

import json
import os
import stat

import pytest

from fakes import FakeKeyring
from mistral_tutor.config import (
    DEFAULT_CONFIG,
    ENV_VAR,
    KEYRING_SERVICE,
    KEYRING_USERNAME,
    ApiKeySource,
    Config,
)

FAKE_KEY = "fake-keychain-key-0001"
FAKE_ENV_KEY = "fake-env-key-0002"
FAKE_FILE_KEY = "fake-file-key-0003"


# ---------------------------------------------------------------------------
# Defaults mirror the shipped config.json
# ---------------------------------------------------------------------------


def test_defaults_match_spec(make_config):
    config = make_config()
    assert config.model == "mistral-small-latest"
    assert config.temperature == 0.3
    assert config.note_source_field == "Sources"
    assert config.max_source_tokens == 6000
    assert config.max_history_turns == 6
    assert config.toggle_shortcut == "Ctrl+Shift+M"
    assert config.explain_shortcut == "Ctrl+Shift+E"
    assert config.send_card_on_grade_help is True
    assert config.deck_sources == {}
    assert config.system_prompt == ""


def test_default_config_dict_has_no_api_key_field():
    assert not any("key" in str(k).lower() for k in DEFAULT_CONFIG)


def test_to_dict_never_contains_api_key(make_config):
    config = make_config(environ={ENV_VAR: FAKE_ENV_KEY})
    assert config.get_api_key() == FAKE_ENV_KEY
    serialized = json.dumps(config.to_dict())
    assert FAKE_ENV_KEY not in serialized
    assert "api_key" not in serialized


# ---------------------------------------------------------------------------
# Deck folder mapping
# ---------------------------------------------------------------------------


def test_resolve_deck_folder_exact_and_subdeck(make_config, tmp_path):
    config = make_config(values={"deck_sources": {"Biology": str(tmp_path)}})
    assert config.resolve_deck_folder("Biology") == str(tmp_path)
    assert config.resolve_deck_folder("Biology::Week 3") == str(tmp_path)


def test_resolve_deck_folder_wildcard(make_config, tmp_path):
    config = make_config(values={"deck_sources": {"History*": str(tmp_path)}})
    assert config.resolve_deck_folder("History::Week 1") == str(tmp_path)
    assert config.resolve_deck_folder("History Exam") == str(tmp_path)
    assert config.resolve_deck_folder("Other Deck") is None


def test_resolve_deck_folder_expands_user(make_config):
    config = make_config(values={"deck_sources": {"ML": "~/ml"}})
    assert config.resolve_deck_folder("ML") == os.path.normpath(os.path.expanduser("~/ml"))


def test_resolve_deck_folder_no_match_or_empty(make_config):
    config = make_config(values={"deck_sources": {"ML": "/tmp/x"}})
    assert config.resolve_deck_folder("Other") is None
    assert config.resolve_deck_folder("") is None


def test_resolve_deck_folder_nearest_ancestor_wins(make_config, tmp_path):
    """Hierarchical fallback: the most specific mapped ancestor is used."""
    general = tmp_path / "general"
    general.mkdir()
    specific = tmp_path / "specific"
    specific.mkdir()
    config = make_config(
        values={
            "deck_sources": {
                "Biology": str(general),
                "Biology::Week 3": str(specific),
            }
        }
    )
    # Two levels below the specific mapping: nearest ancestor wins.
    assert config.resolve_deck_folder("Biology::Week 3::Neurons") == str(specific)
    # Only the general mapping applies here.
    assert config.resolve_deck_folder("Biology::Week 1") == str(general)
    assert config.resolve_deck_folder("Biology") == str(general)


def test_resolve_deck_folder_walks_up_to_top_level(make_config, tmp_path):
    config = make_config(values={"deck_sources": {"Biology": str(tmp_path)}})
    assert (
        config.resolve_deck_folder("Biology::Week 3::Neurons::Synapses") == str(tmp_path)
    )
    assert config.resolve_deck_folder("Chemistry::Week 1") is None


def test_resolve_deck_folder_exact_beats_wildcard_at_same_level(make_config, tmp_path):
    wild = tmp_path / "wild"
    wild.mkdir()
    exact = tmp_path / "exact"
    exact.mkdir()
    config = make_config(
        values={"deck_sources": {"Bio*": str(wild), "Biology": str(exact)}}
    )
    assert config.resolve_deck_folder("Biology") == str(exact)
    assert config.resolve_deck_folder("Biochemistry") == str(wild)


# ---------------------------------------------------------------------------
# API key resolution order: keychain -> env -> secrets.json
# ---------------------------------------------------------------------------


def test_api_key_from_keychain_first(make_config):
    keyring = FakeKeyring(store={(KEYRING_SERVICE, KEYRING_USERNAME): FAKE_KEY})
    config = make_config(keyring=keyring, environ={ENV_VAR: FAKE_ENV_KEY})
    # Keychain wins even when the env var is also set.
    resolved = config.resolve_api_key()
    assert resolved.source == "keychain"
    assert resolved.key == FAKE_KEY
    assert config.get_api_key() == FAKE_KEY


def test_api_key_from_environment_when_keychain_empty(make_config):
    config = make_config(environ={ENV_VAR: FAKE_ENV_KEY})
    resolved = config.resolve_api_key()
    assert resolved.source == "environment"
    assert resolved.key == FAKE_ENV_KEY


def test_api_key_from_secrets_file_last_resort(make_config, tmp_path):
    secrets = tmp_path / "secrets.json"
    secrets.write_text(json.dumps({"mistral_api_key": FAKE_FILE_KEY}), encoding="utf-8")
    config = make_config()  # empty keychain, empty env
    resolved = config.resolve_api_key()
    assert resolved.source == "secrets.json"
    assert resolved.key == FAKE_FILE_KEY


def test_api_key_priority_keychain_over_env_over_file(make_config, tmp_path):
    secrets = tmp_path / "secrets.json"
    secrets.write_text(json.dumps({"mistral_api_key": FAKE_FILE_KEY}), encoding="utf-8")
    keyring = FakeKeyring(store={(KEYRING_SERVICE, KEYRING_USERNAME): FAKE_KEY})

    # env + file, no keychain -> env wins
    config = make_config(environ={ENV_VAR: FAKE_ENV_KEY})
    assert config.resolve_api_key().source == "environment"

    # all three -> keychain wins
    config = make_config(keyring=keyring, environ={ENV_VAR: FAKE_ENV_KEY})
    assert config.resolve_api_key().source == "keychain"


def test_api_key_none_when_nowhere_found(make_config):
    config = make_config()
    assert config.resolve_api_key() is None
    assert config.get_api_key() is None


def test_api_key_keyring_failure_falls_through(make_config):
    config = make_config(keyring=FakeKeyring(fail=True), environ={ENV_VAR: FAKE_ENV_KEY})
    assert config.resolve_api_key().source == "environment"


def test_api_key_corrupt_secrets_file_is_ignored(make_config, tmp_path):
    (tmp_path / "secrets.json").write_text("not json{", encoding="utf-8")
    assert make_config().resolve_api_key() is None


# ---------------------------------------------------------------------------
# set_api_key: keychain primary, chmod-600 secrets.json fallback
# ---------------------------------------------------------------------------


def test_set_api_key_writes_to_keychain(make_config):
    keyring = FakeKeyring()
    config = make_config(keyring=keyring)
    source = config.set_api_key(FAKE_KEY)
    assert source == "keychain"
    assert keyring.store[(KEYRING_SERVICE, KEYRING_USERNAME)] == FAKE_KEY
    # And it is resolvable afterwards.
    assert config.get_api_key() == FAKE_KEY
    # Never written into the add-on config.
    assert FAKE_KEY not in json.dumps(config.to_dict())


def test_set_api_key_falls_back_to_secrets_file_with_chmod_600(make_config, tmp_path):
    config = make_config(keyring=FakeKeyring(fail=True))
    source = config.set_api_key(FAKE_FILE_KEY)
    assert source == "secrets.json"

    secrets = tmp_path / "secrets.json"
    assert secrets.exists()
    if os.name == "posix":
        # Windows has no POSIX mode bits; the chmod is a no-op there.
        mode = stat.S_IMODE(os.stat(secrets).st_mode)
        assert mode == 0o600
    assert json.loads(secrets.read_text(encoding="utf-8"))["mistral_api_key"] == FAKE_FILE_KEY
    assert config.get_api_key() == FAKE_FILE_KEY


def test_set_api_key_empty_or_unwritable(make_config, tmp_path):
    config = make_config()
    assert config.set_api_key("") is None
    assert config.set_api_key("   ") is None
    # Unwritable location (a directory where the file should go).
    blocked = make_config(keyring=FakeKeyring(fail=True), secrets_name="subdir")
    (tmp_path / "subdir").mkdir()
    assert blocked.set_api_key(FAKE_KEY) is None


# ---------------------------------------------------------------------------
# Masking: the key never leaks into reprs or status strings
# ---------------------------------------------------------------------------


def test_api_key_source_repr_masks_key():
    resolved = ApiKeySource(key=FAKE_KEY, source="keychain")
    assert FAKE_KEY not in repr(resolved)
    assert "masked" in repr(resolved)


def test_api_key_status_never_contains_key(make_config):
    config = make_config(environ={ENV_VAR: FAKE_ENV_KEY})
    status = config.api_key_status()
    assert FAKE_ENV_KEY not in status
    assert "environment" in status

    empty = make_config(secrets_name="absent.json")
    assert "No API key found" in empty.api_key_status()


# ---------------------------------------------------------------------------
# update() applies dialog edits
# ---------------------------------------------------------------------------


def test_update_applies_new_values(make_config):
    config = make_config()
    config.update({"model": "mistral-large-latest", "max_history_turns": 10})
    assert config.model == "mistral-large-latest"
    assert config.max_history_turns == 10
    # Untouched values persist.
    assert config.temperature == 0.3


def test_system_prompt_override_round_trips(make_config):
    """The prompt is user-configurable; empty means the built-in default."""
    config = make_config(values={"system_prompt": "You are a helpful tutor."})
    assert config.system_prompt == "You are a helpful tutor."
    assert config.to_dict()["system_prompt"] == "You are a helpful tutor."
    assert make_config().system_prompt == ""
    config.update({"system_prompt": "Custom prompt"})
    assert config.system_prompt == "Custom prompt"


# ---------------------------------------------------------------------------
# Coverage additions: _LazyKeyring and remaining Config edges
# ---------------------------------------------------------------------------


def test_lazy_keyring_without_package():
    import importlib.util

    from mistral_tutor.config import _LazyKeyring

    if importlib.util.find_spec("keyring") is not None:
        pytest.skip("keyring importable in this environment")
    lazy = _LazyKeyring()
    assert lazy.get_password("svc", "user") is None
    with pytest.raises(RuntimeError):
        lazy.set_password("svc", "user", "pw")
    # Second call uses the cached result (no re-import attempt).
    assert lazy.get_password("svc", "user") is None


def test_lazy_keyring_with_fake_module(monkeypatch):
    import sys
    import types

    from mistral_tutor.config import _LazyKeyring

    calls = []
    fake = types.SimpleNamespace(
        get_password=lambda s, u: "fake-keychain-key-0001",
        set_password=lambda s, u, p: calls.append((s, u, p)),
    )
    monkeypatch.setitem(sys.modules, "keyring", fake)
    lazy = _LazyKeyring()
    assert lazy.get_password("svc", "user") == "fake-keychain-key-0001"
    lazy.set_password("svc", "user", "pw")
    assert calls == [("svc", "user", "pw")]


def test_lazy_keyring_backend_raising_is_tolerated(monkeypatch):
    import sys
    import types

    from mistral_tutor.config import _LazyKeyring

    def raising_get(s, u):
        raise RuntimeError("no backend")

    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(get_password=raising_get))
    assert _LazyKeyring().get_password("svc", "user") is None


def test_api_key_secrets_file_non_dict_json(make_config, tmp_path):
    (tmp_path / "secrets.json").write_text('["not", "a", "dict"]', encoding="utf-8")
    assert make_config().resolve_api_key() is None


def test_api_key_secrets_file_alternate_key_name(make_config, tmp_path):
    (tmp_path / "secrets.json").write_text(
        json.dumps({"api_key": FAKE_FILE_KEY}), encoding="utf-8"
    )
    resolved = make_config().resolve_api_key()
    assert resolved is not None and resolved.key == FAKE_FILE_KEY


def test_resolve_deck_folder_skips_empty_patterns(make_config, tmp_path):
    config = make_config(
        values={"deck_sources": {"": "/nonexistent", "   ": "/also-nonexistent", "ML": str(tmp_path)}}
    )
    assert config.resolve_deck_folder("ML::Week 1") == str(tmp_path)
    assert config.resolve_deck_folder("Other") is None


def test_settings_dialog_placeholder_outside_anki():
    from mistral_tutor import config as config_module

    if config_module.QT_AVAILABLE:
        pytest.skip("Qt available in this environment")
    with pytest.raises(RuntimeError):
        config_module.SettingsDialog()


def test_shipped_config_json_matches_defaults():
    """config.json (Anki's standard add-on config file, read by
    addonConfigDefaults/getConfig) must stay in sync with DEFAULT_CONFIG."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "mistral_tutor", "config.json")
    with open(path, encoding="utf-8") as handle:
        shipped = json.load(handle)
    assert shipped == DEFAULT_CONFIG
