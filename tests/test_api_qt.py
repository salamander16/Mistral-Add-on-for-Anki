"""Tests for api.py's real-Qt code path (the ``QT_AVAILABLE = True`` branch).

Outside Anki, api.py falls back to stub QThread/Signal classes. Here we load a
fresh copy of api.py bound to the fake Qt modules (which provide ``QThread``
and ``pyqtSignal``) so the real-Qt import branch and the worker class defined
on a QThread base are exercised. The real ``mistral_tutor.api`` module is never
mutated.
"""

import pytest

import qt_stubs
from qt_stubs import FakeQThread, FakeSignal


@pytest.fixture(scope="module")
def api_qt():
    return qt_stubs.load_with_fake_qt("api.py", "mistral_tutor._api_qt_test")


def test_qt_import_branch_taken(api_qt):
    # The "from aqt.qt import QThread, pyqtSignal" try-body executed.
    assert api_qt.QT_AVAILABLE is True


def test_worker_defined_on_qthread_base(api_qt):
    assert issubclass(api_qt.MistralWorker, FakeQThread)
    # Signals are pyqtSignal descriptors bound per instance.
    assert isinstance(api_qt.MistralWorker.__dict__["tokenReceived"], qt_stubs.FakePyqtSignal)


def test_worker_signals_emit_through_fake_descriptors(api_qt, make_config):
    worker = api_qt.MistralWorker(make_config())
    received = []
    worker.tokenReceived.connect(received.append)
    worker.tokenReceived.emit("chunk")
    assert received == ["chunk"]
    # Each instance gets its own bound signal (no cross-talk).
    other = api_qt.MistralWorker(make_config())
    assert other.tokenReceived is not worker.tokenReceived


def test_worker_runs_request_on_fake_qthread(api_qt, make_config):
    """The Qt-bound worker assembles and streams a request end to end."""
    cfg = make_config()
    cfg.set_api_key("fake-key")

    class FakeResponse:
        status = 200

        def iter_lines(self):
            return [b'data: {"choices":[{"delta":{"content":"Hi"}}]}', b"data: [DONE]"]

    worker = api_qt.MistralWorker(cfg, http_post=lambda *a, **k: FakeResponse())
    tokens, finished = [], []
    worker.tokenReceived.connect(tokens.append)
    worker.requestFinished.connect(finished.append)

    worker.start_request(
        context_block_text="CTX",
        history=[],
        user_message="hello",
        mode=api_qt.RequestMode.CHAT,
    )

    assert tokens == ["Hi"]
    assert finished == ["Hi"]
