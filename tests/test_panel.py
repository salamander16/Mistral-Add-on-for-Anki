"""Tests for panel.py pure helpers (the Qt SidePanel itself needs Anki)."""

import json

import pytest

from mistral_tutor import panel
from mistral_tutor.panel import (
    CLOSED_MAX_WIDTH,
    CLOSED_WIDTH,
    DEFAULT_PANEL_WIDTH,
    MIN_EXPANDED_WIDTH,
    PanelState,
    is_closed,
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
# PanelState: remembers the width to restore when reopening from zero
# ---------------------------------------------------------------------------


def test_panel_state_default_width():
    state = PanelState()
    assert state.target_width() == DEFAULT_PANEL_WIDTH


def test_panel_state_remembers_sane_width():
    state = PanelState()
    state.remember(500)
    assert state.target_width() == 500


def test_panel_state_ignores_accidental_narrow_drag():
    state = PanelState()
    state.remember(500)
    state.remember(MIN_EXPANDED_WIDTH - 1)
    assert state.target_width() == 500  # narrow drag not remembered
    state.remember(None)
    assert state.target_width() == 500


def test_panel_state_remember_boundary():
    state = PanelState()
    state.remember(MIN_EXPANDED_WIDTH)
    assert state.target_width() == MIN_EXPANDED_WIDTH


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


def test_explain_output_has_no_separate_window():
    html = load_panel_html()
    assert 'id="explanation"' not in html
    assert 'id="expl-body"' not in html
    assert 'id="regenerate-btn"' in html  # moved to the chat toolbar
    assert "var el = appendMessage(\"assistant\", text);" in html


def test_card_load_does_not_restore_explain_output():
    html = load_panel_html()
    assert "function loadConversation(messagesJson)" in html
    assert "explanationJson" not in html


# ---------------------------------------------------------------------------
# is_closed: drag-close leaves a sliver (~8px), not 0 — threshold must cover it
# ---------------------------------------------------------------------------


def test_is_closed_covers_drag_sliver():
    assert is_closed(0)
    assert is_closed(CLOSED_WIDTH)  # programmatic close (1px)
    assert is_closed(8)  # measured drag-close sliver
    assert is_closed(CLOSED_MAX_WIDTH)  # boundary


def test_is_closed_open_widths():
    assert not is_closed(CLOSED_MAX_WIDTH + 1)
    assert not is_closed(400)


def test_is_closed_hidden_dock():
    # A hidden dock keeps its old width — visibility must decide, not width.
    assert is_closed(400, visible=False)
    assert is_closed(0, visible=False)
