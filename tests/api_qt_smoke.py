"""Real-Qt responsiveness smoke test; no network or Anki profile is used.

Run with Anki's bundled Python, for example:
    PYTHONPATH=/usr/local/share/anki/app_packages \
        /usr/local/share/anki/python/bin/python tests/api_qt_smoke.py
"""

import json
from pathlib import Path
import sys
import threading
import time
import types

from aqt.qt import QCoreApplication, QThread, QTimer

ROOT = Path(__file__).resolve().parents[1]
# Import api.py without executing the addon package initializer, which expects
# a running Anki main window.
package = types.ModuleType("mistral_tutor")
package.__path__ = [str(ROOT / "mistral_tutor")]
sys.modules["mistral_tutor"] = package

from mistral_tutor import api  # noqa: E402


if not api.QT_AVAILABLE or api.QThread is not QThread:
    raise SystemExit("api.py did not load the real QThread; refusing synchronous fallback")


class FakeConfig:
    model = "mistral-small-latest"
    temperature = 0.3

    def get_api_key(self):
        return "fake-qt-smoke-key"


app = QCoreApplication(["api-qt-smoke"])
main_thread = QThread.currentThread()
main_ident = threading.get_ident()
http_started = threading.Event()
release_http = threading.Event()
events = []
finished = []
tokens = []


def fake_post(url, headers, payload, timeout=60):
    events.append(("http_start", threading.get_ident()))
    http_started.set()
    if not release_http.wait(3):
        raise TimeoutError("test did not release the fake HTTP response")
    events.append(("http_end", threading.get_ident()))
    line = (
        "data: "
        + json.dumps({"choices": [{"delta": {"content": "ok"}}]})
    ).encode()
    return api.HttpResponse(200, [line, b"data: [DONE]"])


worker = api.MistralWorker(FakeConfig(), http_post=fake_post, sleep=lambda _: None)


def on_finished(text):
    events.append(("finished", threading.get_ident(), QThread.currentThread() == main_thread))
    finished.append(text)
    app.quit()


def on_token(text):
    events.append(("token", threading.get_ident(), QThread.currentThread() == main_thread))
    tokens.append(text)


def on_error(message):
    events.append(("error", message))
    app.quit()


def during_http_wait():
    events.append(
        (
            "gui_timer",
            http_started.is_set(),
            QThread.currentThread() == main_thread,
        )
    )
    release_http.set()


worker.tokenReceived.connect(on_token)
worker.requestFinished.connect(on_finished)
worker.errorOccurred.connect(on_error)


def context_factory():
    events.append(("context", threading.get_ident()))
    return "CTX"


started = time.monotonic()
worker.start_request(context_factory, [], "q")
elapsed = time.monotonic() - started
QTimer.singleShot(500, during_http_wait)
QTimer.singleShot(5000, app.quit)
app.exec()
worker.wait(1000)

assert elapsed < 0.15, f"start_request blocked for {elapsed:.3f}s: {events}"
assert finished == ["ok"], events
assert tokens == ["ok"], events
assert not any(event[0] == "error" for event in events), events

context_event = next(event for event in events if event[0] == "context")
assert context_event[1] != main_ident, "context preparation ran on the GUI thread"

http_start = next(event for event in events if event[0] == "http_start")
assert http_start[1] != main_ident, "HTTP ran on the GUI thread"

gui_timer = next(event for event in events if event[0] == "gui_timer")
assert gui_timer[1] is True, "GUI timer fired before HTTP was waiting"
assert gui_timer[2] is True, "GUI timer did not run on the GUI thread"

token_event = next(event for event in events if event[0] == "token")
assert token_event[1] == main_ident, "token slot ran off the GUI thread"
assert token_event[2] is True

finished_event = next(event for event in events if event[0] == "finished")
assert finished_event[1] == main_ident, "completion slot ran off the GUI thread"
assert finished_event[2] is True

print(f"real-Qt smoke passed; start_request returned in {elapsed:.4f}s while HTTP was blocked")
