"""Tests for panel.py pure helpers (the Qt SidePanel itself needs Anki)."""

import json

import pytest

from mistral_tutor import panel
from mistral_tutor.panel import (
    DEFAULT_PANEL_WIDTH,
    MIN_EXPANDED_WIDTH,
    SNAP_COLLAPSE_WIDTH,
    SNAP_EXPAND_WIDTH,
    STRIP_WIDTH,
    PanelState,
    js_str,
    parse_pycmd,
    snap_action,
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
# PanelState: the panel is never fully hidden — "closed" = edge strip
# ---------------------------------------------------------------------------


def test_panel_state_starts_collapsed():
    state = PanelState()
    assert not state.is_expanded()
    assert state.target_width() == STRIP_WIDTH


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
    assert state.target_width() == STRIP_WIDTH
    state.expand()
    assert state.target_width() == 500  # restored on expand


def test_panel_state_collapse_ignores_accidental_narrow_drag():
    state = PanelState()
    state.expand()
    state.collapse(current_width=MIN_EXPANDED_WIDTH - 1)
    state.expand()
    assert state.target_width() == DEFAULT_PANEL_WIDTH  # not the tiny width


def test_panel_state_collapse_without_width_keeps_remembered():
    state = PanelState()
    state.expand()
    state.collapse(current_width=480)
    state.expand()
    state.collapse()  # no width given (e.g. startup)
    state.expand()
    assert state.target_width() == 480


def test_panel_state_toggle_alternates_and_remembers_width():
    state = PanelState()
    assert state.toggle(current_width=600) is True  # collapsed -> expanded
    assert state.is_expanded()
    assert state.toggle(current_width=600) is False  # expanded -> collapsed
    assert not state.is_expanded()
    assert state.target_width() == STRIP_WIDTH
    assert state.toggle() is True  # collapsed -> expanded again
    assert state.target_width() == 600  # remembered width restored


# ---------------------------------------------------------------------------
# snap_action: dragging the edge collapses/expands without ever closing
# ---------------------------------------------------------------------------


def test_snap_collapses_when_expanded_panel_dragged_below_threshold():
    assert snap_action(expanded=True, width=SNAP_COLLAPSE_WIDTH - 1) == "collapse"
    assert snap_action(expanded=True, width=10) == "collapse"


def test_snap_keeps_expanded_at_or_above_threshold():
    assert snap_action(expanded=True, width=SNAP_COLLAPSE_WIDTH) is None
    assert snap_action(expanded=True, width=500) is None


def test_snap_expands_when_strip_dragged_beyond_threshold():
    assert snap_action(expanded=False, width=SNAP_EXPAND_WIDTH + 1) == "expand"
    assert snap_action(expanded=False, width=300) == "expand"


def test_snap_keeps_collapsed_at_or_below_threshold():
    assert snap_action(expanded=False, width=SNAP_EXPAND_WIDTH) is None
    assert snap_action(expanded=False, width=STRIP_WIDTH) is None


def test_snap_rest_widths_never_trigger_opposite_action():
    # A collapsed panel rests at STRIP_WIDTH; an expanded one never rests
    # below SNAP_COLLAPSE_WIDTH — so no oscillation is possible.
    assert snap_action(expanded=False, width=STRIP_WIDTH) is None
    state = PanelState()
    state.expand()
    state.collapse(current_width=MIN_EXPANDED_WIDTH)
    state.expand()
    assert state.target_width() >= SNAP_COLLAPSE_WIDTH
    assert snap_action(expanded=True, width=state.target_width()) is None
