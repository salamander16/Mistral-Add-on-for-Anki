"""Tests for the entry point's Anki-bootstrap module code (``__init__.py``).

When imported inside Anki, ``__init__.py`` takes the ``ANKI_AVAILABLE = True``
branch: it imports ``aqt``, puts the vendored wheels on ``sys.path``, and
instantiates the add-on. Outside Anki those module-level lines never run. Here
we load a fresh copy of ``__init__.py`` bound to the fake ``aqt`` modules so the
bootstrap code is exercised. The real ``mistral_tutor`` package is never
mutated.

Because the cached real ``api`` module has ``QT_AVAILABLE = False`` (no real
Qt), the add-on constructor hits its safety guard and refuses to run — which is
exactly the behavior under test: the bootstrap must fail *visibly* (a stdout
warning) rather than silently or with a stderr write that triggers Anki's error
dialog.
"""

import sys

import pytest

import qt_stubs


@pytest.fixture
def fresh_entrypoint(capsys):
    """Load __init__.py with fake aqt; restore sys.path afterwards.

    Returns (module, captured_stdout). The vendor dir the bootstrap adds to
    sys.path is removed again so other tests are unaffected.
    """
    before_path = list(sys.path)
    module = qt_stubs.load_with_fake_qt("__init__.py", "mistral_tutor._init_qt_test")
    captured = capsys.readouterr()
    # Cleanup: drop the vendored-wheels path the bootstrap inserted.
    sys.path[:] = before_path
    return module, captured


def test_anki_available_branch_taken(fresh_entrypoint):
    module, _ = fresh_entrypoint
    assert module.ANKI_AVAILABLE is True
    # The aqt imports resolved to the fakes.
    assert module.gui_hooks is not None
    assert module.QTimer is not None
    assert module.QShortcut is not None
    assert module.QKeySequence is not None


def test_bootstrap_refuses_without_qt_worker_and_warns_on_stdout(fresh_entrypoint):
    module, captured = fresh_entrypoint
    # Constructor guard: ANKI_AVAILABLE but no Qt worker -> refuse, don't run
    # API calls synchronously on the GUI thread. The bootstrap catches this and
    # leaves _addon as None.
    assert module._addon is None
    # The failure is reported visibly on stdout (never stderr).
    assert "add-on failed to load" in captured.out
    assert "GUI thread" in captured.out
    assert captured.err == ""


def test_vendor_directory_added_to_sys_path():
    """The bootstrap puts the bundled wheels dir on sys.path inside Anki."""
    before_path = list(sys.path)
    try:
        module = qt_stubs.load_with_fake_qt("__init__.py", "mistral_tutor._init_qt_test2")
        vendor_dir = module._VENDOR_DIR
        assert vendor_dir.endswith("vendor")
        assert vendor_dir in sys.path
    finally:
        sys.path[:] = before_path
