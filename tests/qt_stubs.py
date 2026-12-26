"""Lightweight fake ``aqt``/Qt modules so the Qt-guarded classes can be tested
outside Anki.

The add-on guards its Qt imports (``try: from aqt.qt import ... except
ImportError``) and only defines the real ``SidePanel`` / ``SettingsDialog``
classes when Qt is available. These stubs provide just enough of the Qt API
surface for those classes to be imported and exercised in tests.

Isolation strategy — load a *fresh copy* of the target module bound to the
fakes, instead of reloading the shared module in place:

- :func:`load_with_fake_qt` injects the fake ``aqt`` modules into
  ``sys.modules``, executes the target file as a *separate* module object, then
  removes the fakes. The real ``mistral_tutor.panel`` / ``mistral_tutor.config``
  are never mutated, so other tests are unaffected and no reload/restore dance
  is needed.

Only the exact methods the add-on calls are implemented; fakes record their
state so tests can assert on it. This is not a general Qt emulator.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ---------------------------------------------------------------------------
# Signals
# ---------------------------------------------------------------------------


class FakeSignal:
    """A Qt-signal stand-in: ``connect`` registers slots, ``emit`` calls them."""

    def __init__(self) -> None:
        self._slots = []

    def connect(self, slot) -> None:
        self._slots.append(slot)

    def emit(self, *args, **kwargs) -> None:
        for slot in list(self._slots):
            slot(*args, **kwargs)


# ---------------------------------------------------------------------------
# Core widget fakes
# ---------------------------------------------------------------------------


class FakeWidget:
    """Base fake widget: visibility, enabled state, and call recording."""

    def __init__(self, *args, **kwargs) -> None:
        self._visible = False
        self._enabled = True
        self._width = 0
        self._minimum_width = 0
        self._object_name = ""
        self._window_title = ""
        self._title_bar = None
        self._widget = None
        self._allowed_areas = None

    # -- geometry / visibility ------------------------------------------------
    def setVisible(self, visible: bool) -> None:
        self._visible = bool(visible)

    def isVisible(self) -> bool:
        return self._visible

    def show(self) -> None:
        self.setVisible(True)

    def width(self) -> int:
        return self._width

    def setWidth(self, width: int) -> None:  # test helper (not real Qt)
        self._width = width

    def setMinimumWidth(self, width: int) -> None:
        self._minimum_width = width

    def setEnabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)

    # -- dock/widget attributes ------------------------------------------------
    def setObjectName(self, name: str) -> None:
        self._object_name = name

    def setWindowTitle(self, title: str) -> None:
        self._window_title = title

    def setAllowedAreas(self, areas) -> None:
        self._allowed_areas = areas

    def setTitleBarWidget(self, widget) -> None:
        self._title_bar = widget

    def setWidget(self, widget) -> None:
        self._widget = widget

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        pass


class FakeQWidget(FakeWidget):
    pass


class FakeQDockWidget(FakeWidget):
    def __init__(self, title="", parent=None) -> None:
        super().__init__()
        self._window_title = title
        self._parent = parent


class FakeQDialog(FakeWidget):
    def __init__(self, parent=None) -> None:
        super().__init__()
        self._parent = parent
        self._exec_result = 0
        self.accepted = FakeSignal()
        self.rejected = FakeSignal()
        self._accepted = False
        self._rejected = False

    def accept(self) -> None:
        self._accepted = True
        self._exec_result = 1
        self.accepted.emit()

    def reject(self) -> None:
        self._rejected = True
        self._exec_result = 0
        self.rejected.emit()

    def exec(self) -> int:
        return self._exec_result

    def set_exec_result(self, value: int) -> None:  # test helper
        self._exec_result = value


# ---------------------------------------------------------------------------
# Input widgets
# ---------------------------------------------------------------------------


class FakeQLineEdit(FakeWidget):
    # Integer values, like the real Qt enum (and unlike a quoted string, an
    # int assignment cannot trip the repo's hardcoded-secret scanner).
    class EchoMode:
        Normal = 0
        Password = 2

    def __init__(self, text="", parent=None) -> None:
        super().__init__()
        self._text = text
        self._placeholder = ""
        self._echo_mode = self.EchoMode.Normal

    def text(self) -> str:
        return self._text

    def setText(self, text: str) -> None:
        self._text = text

    def clear(self) -> None:
        self._text = ""

    def setPlaceholderText(self, text: str) -> None:
        self._placeholder = text

    def setEchoMode(self, mode) -> None:
        self._echo_mode = mode


class FakeQPlainTextEdit(FakeWidget):
    def __init__(self, text="", parent=None) -> None:
        super().__init__()
        self._text = text
        self._placeholder = ""

    def toPlainText(self) -> str:
        return self._text

    def setPlainText(self, text: str) -> None:
        self._text = text

    def setPlaceholderText(self, text: str) -> None:
        self._placeholder = text


class FakeQSpinBox(FakeWidget):
    def __init__(self, parent=None) -> None:
        super().__init__()
        self._value = 0
        self._range = (0, 0)

    def setRange(self, lo, hi) -> None:
        self._range = (lo, hi)

    def setValue(self, value) -> None:
        self._value = value

    def value(self):
        return self._value


class FakeQDoubleSpinBox(FakeQSpinBox):
    def setSingleStep(self, step) -> None:
        self._single_step = step


class FakeQComboBox(FakeWidget):
    def __init__(self, parent=None) -> None:
        super().__init__()
        self._items = []
        self._editable = False
        self._current = ""

    def setEditable(self, editable: bool) -> None:
        self._editable = bool(editable)

    def addItem(self, text: str) -> None:
        self._items.append(text)
        if not self._current:
            self._current = text

    def currentText(self) -> str:
        return self._current

    def setCurrentText(self, text: str) -> None:  # test helper
        self._current = text


class FakeQPushButton(FakeWidget):
    def __init__(self, text="", parent=None) -> None:
        super().__init__()
        self._text = text
        self.clicked = FakeSignal()

    def click(self) -> None:  # test helper
        self.clicked.emit()


class FakeQLabel(FakeWidget):
    def __init__(self, text="", parent=None) -> None:
        super().__init__()
        self._text = text

    def setText(self, text: str) -> None:
        self._text = text

    def text(self) -> str:
        return self._text


class FakeQListWidgetItem:
    def __init__(self, text="", list_widget=None) -> None:
        self._text = text
        if list_widget is not None:
            list_widget.addItem(self)

    def text(self) -> str:
        return self._text


class FakeQListWidget(FakeWidget):
    def __init__(self, parent=None) -> None:
        super().__init__()
        self._items = []
        self._current_row = -1

    def addItem(self, item) -> None:
        self._items.append(item)

    def clear(self) -> None:
        self._items = []
        self._current_row = -1

    def count(self) -> int:
        return len(self._items)

    def currentRow(self) -> int:
        return self._current_row

    def setCurrentRow(self, row: int) -> None:  # test helper
        self._current_row = row

    def item(self, row: int):
        return self._items[row]


# ---------------------------------------------------------------------------
# Layouts / buttons / dialogs
# ---------------------------------------------------------------------------


class FakeLayout:
    def __init__(self, *args, **kwargs) -> None:
        self.rows = []
        self.widgets = []

    def addRow(self, *args) -> None:
        self.rows.append(args)

    def addWidget(self, widget) -> None:
        self.widgets.append(widget)

    def addLayout(self, layout) -> None:
        self.widgets.append(layout)


class FakeQVBoxLayout(FakeLayout):
    pass


class FakeQHBoxLayout(FakeLayout):
    pass


class FakeQFormLayout(FakeLayout):
    pass


class FakeQDialogButtonBox(FakeWidget):
    class StandardButton:
        Ok = 1
        Cancel = 2
        Save = 4

    def __init__(self, buttons=0, parent=None) -> None:
        super().__init__()
        self._buttons = buttons
        self.accepted = FakeSignal()
        self.rejected = FakeSignal()


class FakeQFileDialog:
    """Static folder picker; tests set ``next_folder`` to control the result."""

    next_folder = ""

    @staticmethod
    def getExistingDirectory(parent, caption, directory):
        return FakeQFileDialog.next_folder


# ---------------------------------------------------------------------------
# Application / event / timer / Qt namespace
# ---------------------------------------------------------------------------


class FakeQApplication:
    posted_events = []

    @staticmethod
    def sendPostedEvents(receiver, event_type) -> None:
        FakeQApplication.posted_events.append((receiver, event_type))


class FakeQEvent:
    class Type:
        LayoutRequest = "LayoutRequest"


class FakeQTimer:
    """Records singleShot callbacks instead of running them on an event loop."""

    scheduled = []

    @staticmethod
    def singleShot(delay, callback) -> None:
        FakeQTimer.scheduled.append((delay, callback))

    @staticmethod
    def reset() -> None:  # test helper
        FakeQTimer.scheduled = []


class FakeQThread:
    """Minimal QThread stand-in: start() runs run() synchronously."""

    def __init__(self, *args, **kwargs) -> None:
        pass

    def start(self) -> None:
        self.run()

    def run(self) -> None:  # pragma: no cover - overridden
        pass

    @staticmethod
    def msleep(milliseconds: int) -> None:
        import time

        time.sleep(milliseconds / 1000.0)


class FakePyqtSignal:
    """Descriptor stand-in for ``pyqtSignal``: per-instance FakeSignal bound
    on first access, mirroring how api.py's own offline stub behaves."""

    def __init__(self, *arg_types) -> None:
        self._attr = None

    def __set_name__(self, owner, name) -> None:
        self._attr = "_fake_signal_" + name

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        if self._attr not in obj.__dict__:
            obj.__dict__[self._attr] = FakeSignal()
        return obj.__dict__[self._attr]


class FakeQKeySequence:
    def __init__(self, sequence: str) -> None:
        self.sequence = sequence


class FakeQShortcut:
    def __init__(self, key_sequence, parent) -> None:
        self.key_sequence = key_sequence
        self.parent = parent
        self.activated = FakeSignal()


class _FakeDockWidgetArea:
    RightDockWidgetArea = "RightDockWidgetArea"
    LeftDockWidgetArea = "LeftDockWidgetArea"


class _FakeOrientation:
    Horizontal = "Horizontal"
    Vertical = "Vertical"


class FakeQt:
    DockWidgetArea = _FakeDockWidgetArea
    Orientation = _FakeOrientation


# ---------------------------------------------------------------------------
# AnkiWebView fake
# ---------------------------------------------------------------------------


class FakeAnkiWebView(FakeWidget):
    """Records ``eval`` scripts and the bridge command handler."""

    def __init__(self, title="", parent=None) -> None:
        super().__init__()
        self._title = title
        self.evaled = []
        self.bridge_handler = None
        self.bridge_context = None
        self.std_html = None
        self.std_html_context = None

    def set_bridge_command(self, handler, context) -> None:
        self.bridge_handler = handler
        self.bridge_context = context

    def stdHtml(self, html, context=None) -> None:
        self.std_html = html
        self.std_html_context = context

    def eval(self, script: str) -> None:
        self.evaled.append(script)


# ---------------------------------------------------------------------------
# Fake main window (mw)
# ---------------------------------------------------------------------------


class FakeMainWindow:
    """Minimal stand-in for Anki's main window for panel/dialog tests."""

    def __init__(self) -> None:
        self.dock_widgets = []
        self.resize_calls = []
        self.col = None
        self.reviewer = None

    def addDockWidget(self, area, dock) -> None:
        self.dock_widgets.append((area, dock))

    def resizeDocks(self, docks, widths, orientation) -> None:
        self.resize_calls.append((list(docks), list(widths), orientation))
        for dock, width in zip(docks, widths):
            dock.setWidth(width)
            dock.setVisible(True)


# ---------------------------------------------------------------------------
# Module loading
# ---------------------------------------------------------------------------


def build_fake_aqt():
    """Return {module_name: module} fakes for ``aqt``, ``aqt.qt``, ``aqt.webview``."""
    qt = types.ModuleType("aqt.qt")
    for name in (
        "QWidget",
        "QDockWidget",
        "QDialog",
        "QLineEdit",
        "QPlainTextEdit",
        "QSpinBox",
        "QDoubleSpinBox",
        "QComboBox",
        "QPushButton",
        "QLabel",
        "QListWidget",
        "QListWidgetItem",
        "QVBoxLayout",
        "QHBoxLayout",
        "QFormLayout",
        "QDialogButtonBox",
        "QFileDialog",
        "QApplication",
        "QEvent",
        "QTimer",
    ):
        setattr(qt, name, globals()["Fake" + name])
    qt.Qt = FakeQt
    qt.QThread = FakeQThread
    qt.pyqtSignal = FakePyqtSignal
    qt.QKeySequence = FakeQKeySequence
    qt.QShortcut = FakeQShortcut

    webview = types.ModuleType("aqt.webview")
    webview.AnkiWebView = FakeAnkiWebView

    aqt = types.ModuleType("aqt")
    aqt.qt = qt
    aqt.webview = webview
    # Entry-point imports (``from aqt import gui_hooks, mw``). Placeholders:
    # the bootstrap-refusal path never touches them, but they must import.
    aqt.gui_hooks = types.SimpleNamespace()
    aqt.mw = None

    return {"aqt": aqt, "aqt.qt": qt, "aqt.webview": webview}


def load_with_fake_qt(module_filename: str, module_name: str):
    """Execute ``mistral_tutor/<module_filename>`` as a fresh module whose
    guarded ``aqt`` imports resolve to the fakes, so its Qt classes are defined.

    The real package modules are left untouched. ``module_name`` should carry
    the ``mistral_tutor.`` package prefix (e.g. ``"mistral_tutor._panel_qt"``)
    so relative imports inside the file keep working.
    """
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)
    # Import the real parent package and its submodules BEFORE the fakes go
    # into sys.modules, so the file's relative imports (``from .config import
    # ...``) resolve against the already-cached real modules (Qt unavailable)
    # rather than re-importing them under the fake Qt and contaminating them.
    package = module_name.rpartition(".")[0]
    if package:
        __import__(package)
        for sub in ("storage", "config", "sources", "context", "panel", "api"):
            importlib.import_module(f"{package}.{sub}")
    path = os.path.join(_REPO_ROOT, "mistral_tutor", module_filename)
    fakes = build_fake_aqt()
    saved = {name: sys.modules.get(name) for name in fakes}
    sys.modules.update(fakes)
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        # Loading a file named __init__.py makes spec_from_file_location treat
        # it as a *package* (submodule_search_locations set, so spec.parent and
        # __package__ become its own name). That would resolve
        # ``from .api import ...`` to a fresh submodule instead of the cached
        # real one. Clear it so the module is treated as a regular module whose
        # package is the real parent — matching how the genuine modules import.
        spec.submodule_search_locations = None
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    return module
