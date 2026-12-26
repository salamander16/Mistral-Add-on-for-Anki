"""Tests for panel.py pure helpers (the Qt SidePanel itself needs Anki)."""

import json

import pytest

from mistral_tutor import panel
from mistral_tutor.panel import (
    CLOSED_WIDTH,
    DEFAULT_PANEL_WIDTH,
    MIN_EXPANDED_WIDTH,
    PanelState,
    js_str,
    load_panel_html,
    parse_pycmd,
)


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


# ---------------------------------------------------------------------------
# PanelState: "closed" = zero width, only the dotted handle remains
# ---------------------------------------------------------------------------


def test_panel_state_starts_closed():
    state = PanelState()
    assert not state.is_expanded()
    assert state.target_width() == CLOSED_WIDTH


def test_panel_state_expand_uses_default_width_initially():
    state = PanelState()
    state.expand()
    assert state.is_expanded()
    assert state.target_width() == DEFAULT_PANEL_WIDTH


def test_panel_state_collapse_remembers_sane_width():
    state = PanelState()
    state.expand()
    state.collapse(current_width=500)
    assert not state.is_expanded()
    assert state.target_width() == CLOSED_WIDTH
    state.expand()
    assert state.target_width() == 500  # restored on reopen


def test_panel_state_collapse_ignores_accidental_narrow_drag():
    state = PanelState()
    state.expand()
    state.collapse(current_width=MIN_EXPANDED_WIDTH - 1)
    state.expand()
    assert state.target_width() == DEFAULT_PANEL_WIDTH  # not the tiny width


def test_panel_state_toggle_alternates_and_remembers_width():
    state = PanelState()
    assert state.toggle(current_width=600) is True  # closed -> open
    assert state.is_expanded()
    assert state.toggle(current_width=600) is False  # open -> closed
    assert not state.is_expanded()
    assert state.target_width() == CLOSED_WIDTH
    assert state.toggle() is True  # closed -> open again
    assert state.target_width() == 600  # remembered width restored


def test_panel_state_sync_width_tracks_manual_drags():
    state = PanelState()
    state.sync_width(500)
    assert state.is_expanded()
    state.sync_width(0)  # dragged all the way to zero
    assert not state.is_expanded()
    state.sync_width(CLOSED_WIDTH)  # 1px is still "closed"
    assert not state.is_expanded()
    state.sync_width(2)
    assert state.is_expanded()


# ---------------------------------------------------------------------------
# load_panel_html: panel.js + MathJax bundle inlined into panel.html
# ---------------------------------------------------------------------------


def test_load_panel_html_inlines_everything():
    html = load_panel_html()
    assert "/* INLINE_PANEL_JS */" not in html
    assert "/* INLINE_MATHJAX */" not in html
    assert "function formatText" in html  # panel.js inlined
    assert "function typesetMath" in html  # math helper inlined
    assert "window.MathJax" in html  # MathJax config present
    assert len(html) > 1_000_000  # ~1.3 MB MathJax bundle inlined


def test_load_panel_html_script_tags_stay_balanced():
    # The inlined bundle must not contain tags that would truncate the page.
    html = load_panel_html()
    assert html.count("<script") == html.count("</script>")
