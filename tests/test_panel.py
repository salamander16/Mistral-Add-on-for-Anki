"""Tests for panel.py pure helpers (the Qt SidePanel itself needs Anki)."""

import json

import pytest

from mistral_tutor import panel
from mistral_tutor.panel import js_str, parse_pycmd


def test_js_str_roundtrips_through_json():
    tricky = 'quote " newline\n unicode é $x^2$ </script> \\ backslash'
    assert json.loads(js_str(tricky)) == tricky


def test_js_str_escapes_for_safe_eval():
    # A closing script tag must not break out of the eval string.
    encoded = js_str("</script><script>alert(1)</script>")
    assert "</script>" not in encoded


def test_parse_pycmd_actions():
    assert parse_pycmd("send:what is this?") == ("send", "what is this?")
    assert parse_pycmd("send:") == ("send", "")
    assert parse_pycmd("clear") == ("clear", "")
    assert parse_pycmd("regenerate") == ("regenerate", "")
    assert parse_pycmd("stop") == ("stop", "")
    assert parse_pycmd("settings") == ("settings", "")


def test_parse_pycmd_unknown_and_empty():
    assert parse_pycmd("bogus command") == ("unknown", "bogus command")
    assert parse_pycmd("") == ("unknown", "")
    assert parse_pycmd("  clear  ") == ("clear", "")


def test_panel_module_imports_without_qt():
    assert panel.QT_AVAILABLE is False
    with pytest.raises(RuntimeError):
        panel.SidePanel(object())
