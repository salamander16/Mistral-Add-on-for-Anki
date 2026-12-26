"""Tests for api.py: message assembly, SSE parsing, retry/backoff, the
worker loop (via the Qt stubs), and runtime key-leakage checks.

All keys and tokens here are fake.
"""

import json
import urllib.error
import urllib.request

import pytest

from mistral_tutor import api as api_module
from mistral_tutor.api import (
    API_URL,
    EXPLAIN_REQUEST_ANSWER,
    EXPLAIN_REQUEST_QUESTION,
    SYSTEM_PROMPT,
    HttpResponse,
    MistralWorker,
    RequestMode,
    backoff_delay,
    build_messages,
    iter_sse_content,
    parse_sse_data,
    redact_secret,
    urllib_post,
)
from mistral_tutor.storage import ChatMessage

FAKE_KEY = "fake-worker-key-0004"


def sse_line(content):
    return ("data: " + json.dumps({"choices": [{"delta": {"content": content}}]})).encode()


def make_worker(make_config, http_post, sleep=None, environ=None, max_retries=5):
    config = make_config(environ=environ if environ is not None else { "MISTRAL_API_KEY": FAKE_KEY})
    return MistralWorker(
        config,
        http_post=http_post,
        sleep=sleep or (lambda seconds: None),
        max_retries=max_retries,
    )


# ---------------------------------------------------------------------------
# Message assembly
# ---------------------------------------------------------------------------


def test_build_messages_order_and_structure():
    history = [ChatMessage("user", "earlier question"), ChatMessage("assistant", "earlier answer")]
    messages = build_messages("SYS", "CTX", history, "new question")

    assert [m["role"] for m in messages] == ["system", "system", "user", "assistant", "user"]
    assert messages[0]["content"] == "SYS"
    assert messages[1]["content"] == "CONTEXT:\nCTX"
    assert messages[2]["content"] == "earlier question"
    assert messages[3]["content"] == "earlier answer"
    assert messages[4]["content"] == "new question"


def test_build_messages_accepts_dict_history_and_skips_empty():
    history = [{"role": "user", "content": "hi"}, {"role": "", "content": ""}, {"role": "user"}]
    messages = build_messages("SYS", "CTX", history, "q")
    assert [m["content"] for m in messages] == ["SYS", "CONTEXT:\nCTX", "hi", "q"]


def test_explain_request_constants_match_spec():
    assert EXPLAIN_REQUEST_QUESTION == "EXPLAIN this card's concept. Do not reveal the answer."
    assert EXPLAIN_REQUEST_ANSWER == "EXPLAIN why this answer is correct, step by step."


def test_system_prompt_contains_core_rules():
    assert "Protect active recall" in SYSTEM_PROMPT
    assert "Never reveal or closely paraphrase the answer" in SYSTEM_PROMPT
    assert "SOURCE EXCERPTS" in SYSTEM_PROMPT


def test_system_prompt_has_no_personal_data():
    """The shipped default prompt must stay generic (public repo)."""
    for marker in ("Sander", "Leuven", "Dutch", "w03-backprop", "Machine Learning"):
        assert marker not in SYSTEM_PROMPT


def test_worker_uses_configured_system_prompt_when_set(make_config):
    captured = {}

    def fake_post(url, headers, payload, timeout=60):
        captured["payload"] = payload
        return HttpResponse(200, [sse_line("ok"), b"data: [DONE]"])

    config = make_config(
        values={"system_prompt": "Custom tutor prompt"},
        environ={"MISTRAL_API_KEY": FAKE_KEY},
    )
    worker = MistralWorker(config, http_post=fake_post, sleep=lambda s: None)
    worker.start_request("CTX", [], "q")

    assert captured["payload"]["messages"][0]["content"] == "Custom tutor prompt"


def test_worker_explicit_prompt_param_beats_config(make_config):
    captured = {}

    def fake_post(url, headers, payload, timeout=60):
        captured["payload"] = payload
        return HttpResponse(200, [sse_line("ok"), b"data: [DONE]"])

    config = make_config(
        values={"system_prompt": "Configured prompt"},
        environ={"MISTRAL_API_KEY": FAKE_KEY},
    )
    worker = MistralWorker(config, http_post=fake_post, sleep=lambda s: None)
    worker.start_request("CTX", [], "q", system_prompt="Explicit prompt")

    assert captured["payload"]["messages"][0]["content"] == "Explicit prompt"


# ---------------------------------------------------------------------------
# SSE parsing
# ---------------------------------------------------------------------------


def test_parse_sse_data_extracts_content_delta():
    payload = json.dumps({"choices": [{"delta": {"content": "Hello"}}]})
    assert parse_sse_data(payload) == "Hello"


def test_parse_sse_data_edge_cases():
    assert parse_sse_data("[DONE]") is None
    assert parse_sse_data("") is None
    assert parse_sse_data("not json") is None
    assert parse_sse_data(json.dumps({"choices": []})) is None
    assert parse_sse_data(json.dumps({"choices": [{"delta": {}}]})) is None
    assert parse_sse_data(json.dumps({"choices": [{"delta": {"content": ""}}]})) is None


def test_iter_sse_content_streams_until_done():
    lines = [
        b": keepalive comment",
        b"",
        sse_line("Hel"),
        sse_line("lo"),
        b"data: [DONE]",
        sse_line("ignored after done"),
    ]
    assert list(iter_sse_content(lines)) == ["Hel", "lo"]


# ---------------------------------------------------------------------------
# Backoff
# ---------------------------------------------------------------------------


def test_backoff_delay_exponential_and_capped():
    assert backoff_delay(0) == 2.0
    assert backoff_delay(1) == 4.0
    assert backoff_delay(2) == 8.0
    assert backoff_delay(10) == 60.0  # capped


# ---------------------------------------------------------------------------
# MistralWorker loop (Qt stubs outside Anki)
# ---------------------------------------------------------------------------


def test_worker_streams_tokens_and_finishes(make_config):
    captured = {}

    def fake_post(url, headers, payload, timeout=60):
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = payload
        return HttpResponse(200, [sse_line("Hello"), sse_line(" world"), b"data: [DONE]"])

    worker = make_worker(make_config, fake_post)
    worker.start_request("CTX", [], "question?", mode=RequestMode.CHAT)

    assert captured["url"] == API_URL
    payload = captured["payload"]
    assert payload["model"] == "mistral-small-latest"
    assert payload["temperature"] == 0.3
    assert payload["stream"] is True
    assert payload["messages"][-1] == {"role": "user", "content": "question?"}
    assert payload["messages"][0]["content"] == SYSTEM_PROMPT

    tokens = [args[0] for args in worker.tokenReceived.emissions]
    assert tokens == ["Hello", " world"]
    assert worker.requestFinished.emissions == [("Hello world",)]
    assert worker.errorOccurred.emissions == []
    assert worker.last_mode is RequestMode.CHAT


def test_context_factory_is_deferred_until_worker_run(make_config, monkeypatch):
    events = []

    def context_factory():
        events.append("context")
        return "CTX"

    def fake_post(url, headers, payload, timeout=60):
        events.append("http")
        return HttpResponse(200, [sse_line("ok"), b"data: [DONE]"])

    worker = make_worker(make_config, fake_post)
    monkeypatch.setattr(worker, "start", lambda: events.append("start"))

    worker.start_request(context_factory, [], "q")

    assert events == ["start"]  # factory did not run on the caller's thread

    worker.run()

    assert events == ["start", "context", "http"]
    assert worker.requestFinished.emissions == [("ok",)]


def test_context_factory_error_is_reported_without_http(make_config):
    def bad_context():
        raise OSError("bad source")

    def fake_post(url, headers, payload, timeout=60):
        raise AssertionError("HTTP must not run after context preparation fails")

    worker = make_worker(make_config, fake_post)
    worker.start_request(bad_context, [], "q")

    assert len(worker.errorOccurred.emissions) == 1
    message = worker.errorOccurred.emissions[0][0]
    assert "Could not prepare card context" in message
    assert "bad source" in message
    assert worker.requestFinished.emissions == []


def test_worker_without_api_key_reports_error_and_never_calls_http(make_config):
    def fake_post(url, headers, payload, timeout=60):
        raise AssertionError("HTTP must not be called without an API key")

    config = make_config(environ={})
    worker = MistralWorker(config, http_post=fake_post, sleep=lambda s: None)
    worker.start_request("CTX", [], "q")

    assert len(worker.errorOccurred.emissions) == 1
    assert "No Mistral API key" in worker.errorOccurred.emissions[0][0]
    assert worker.requestFinished.emissions == []


def test_worker_retries_429_with_exponential_backoff(make_config):
    calls = []
    sleeps = []

    def fake_post(url, headers, payload, timeout=60):
        calls.append(1)
        if len(calls) < 3:
            return HttpResponse(429, [])
        return HttpResponse(200, [sse_line("ok"), b"data: [DONE]"])

    worker = make_worker(make_config, fake_post, sleep=sleeps.append)
    worker.start_request("CTX", [], "q")

    assert len(calls) == 3
    assert [args[0] for args in worker.retryNotice.emissions] == [1, 2]
    assert sleeps == [2.0, 4.0]  # exponential backoff
    assert worker.requestFinished.emissions == [("ok",)]


def test_worker_gives_up_after_max_retries_on_429(make_config):
    def fake_post(url, headers, payload, timeout=60):
        return HttpResponse(429, [])

    worker = make_worker(make_config, fake_post, max_retries=3)
    worker.start_request("CTX", [], "q")

    assert len(worker.retryNotice.emissions) == 3
    assert len(worker.errorOccurred.emissions) == 1
    assert "rate limit" in worker.errorOccurred.emissions[0][0].lower()
    assert worker.requestFinished.emissions == []


def test_worker_reports_api_errors_without_retry(make_config):
    sleeps = []

    def fake_post(url, headers, payload, timeout=60):
        return HttpResponse(500, [])

    worker = make_worker(make_config, fake_post, sleep=sleeps.append)
    worker.start_request("CTX", [], "q")

    assert sleeps == []  # no retry for non-429 errors
    assert len(worker.errorOccurred.emissions) == 1
    assert "500" in worker.errorOccurred.emissions[0][0]


def test_worker_reports_connection_errors_without_retry(make_config):
    sleeps = []

    def fake_post(url, headers, payload, timeout=60):
        raise OSError("network unreachable")

    worker = make_worker(make_config, fake_post, sleep=sleeps.append)
    worker.start_request("CTX", [], "q")

    assert sleeps == []
    assert len(worker.errorOccurred.emissions) == 1
    assert "network unreachable" in worker.errorOccurred.emissions[0][0]


def test_worker_cancel_stops_streaming(make_config):
    worker = None

    def fake_post(url, headers, payload, timeout=60):
        def lines():
            yield sse_line("first")
            worker.cancel()
            yield sse_line("second")
            yield b"data: [DONE]"

        return HttpResponse(200, lines())

    worker = make_worker(make_config, fake_post)
    worker.start_request("CTX", [], "q")

    tokens = [args[0] for args in worker.tokenReceived.emissions]
    assert tokens == ["first"]
    assert worker.requestFinished.emissions == []


def test_worker_explain_mode_is_recorded(make_config):
    def fake_post(url, headers, payload, timeout=60):
        return HttpResponse(200, [sse_line("explanation"), b"data: [DONE]"])

    worker = make_worker(make_config, fake_post)
    worker.start_request("CTX", [], EXPLAIN_REQUEST_QUESTION, mode=RequestMode.EXPLAIN)

    assert worker.last_mode is RequestMode.EXPLAIN
    assert worker.last_user_message == EXPLAIN_REQUEST_QUESTION
    assert worker.requestFinished.emissions == [("explanation",)]


# ---------------------------------------------------------------------------
# Runtime leakage: the key only ever appears in the Authorization header
# ---------------------------------------------------------------------------


def test_api_key_never_leaks_into_signals_or_errors(make_config):
    captured = {}

    def fake_post(url, headers, payload, timeout=60):
        captured["headers"] = headers
        return HttpResponse(200, [sse_line("answer"), b"data: [DONE]"])

    worker = make_worker(make_config, fake_post)
    worker.start_request("CTX", [ChatMessage("user", "prev")], "q")

    # The one legitimate place: the HTTPS Authorization header.
    assert captured["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"

    # Nowhere else: not in any signal emission, not in the payload messages.
    all_emissions = (
        worker.tokenReceived.emissions
        + worker.requestFinished.emissions
        + worker.errorOccurred.emissions
        + worker.retryNotice.emissions
    )
    assert FAKE_KEY not in str(all_emissions)
    assert FAKE_KEY not in json.dumps(captured.get("payload", {}))


def test_api_key_not_in_error_message_on_failure(make_config):
    def fake_post(url, headers, payload, timeout=60):
        raise OSError(f"connection failed for key {FAKE_KEY}")  # simulated echo

    worker = make_worker(make_config, fake_post)
    worker.start_request("CTX", [], "q")

    # Even if a transport error echoes the key, the worker must not propagate
    # credentials into UI-bound signals... currently the raw exception text is
    # shown; this test documents the requirement.
    message = worker.errorOccurred.emissions[0][0]
    assert FAKE_KEY not in message, "error signal leaked the API key"


# ---------------------------------------------------------------------------
# Coverage additions: stub Qt shim, transport, and remaining error paths
# ---------------------------------------------------------------------------


def test_stub_signal_connect_invokes_slots(make_config):
    if api_module.QT_AVAILABLE:
        pytest.skip("real Qt in use; stub shim not active")
    received = []

    def fake_post(url, headers, payload, timeout=60):
        return HttpResponse(200, [sse_line("hi"), b"data: [DONE]"])

    worker = make_worker(make_config, fake_post)
    worker.tokenReceived.connect(received.append)
    worker.start_request("CTX", [], "q")
    assert received == ["hi"]
    # Class-level access returns the descriptor itself (obj=None branch).
    assert MistralWorker.tokenReceived is not None
    # Exercise the stub QThread shim.
    api_module.QThread.msleep(1)


def test_parse_sse_data_non_dict_json():
    assert parse_sse_data("[1, 2]") is None  # list has no .get
    assert parse_sse_data('"just a string"') is None
    assert parse_sse_data("42") is None


def test_iter_sse_content_accepts_str_lines():
    lines = ["data: " + json.dumps({"choices": [{"delta": {"content": "yo"}}]}), "data: [DONE]"]
    assert list(iter_sse_content(lines)) == ["yo"]


def test_redact_secret_empty_secret_returns_text_unchanged():
    assert redact_secret("hello", "") == "hello"
    assert redact_secret("hello world", "world") == "hello ***redacted***"


def test_urllib_post_success(monkeypatch):
    captured = {}

    class FakeResponse:
        status = 200

        def __iter__(self):
            return iter([b"data: x"])

    def fake_urlopen(request, timeout=0):
        captured["data"] = request.data
        captured["header"] = request.headers.get("Authorization")
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    response = urllib_post(API_URL, {"Authorization": "Bearer fake-key"}, {"model": "m"})
    assert response.status == 200
    assert list(response.iter_lines()) == [b"data: x"]
    assert json.loads(captured["data"].decode()) == {"model": "m"}
    assert captured["header"] == "Bearer fake-key"


def test_urllib_post_http_error_returns_status(monkeypatch):
    def fake_urlopen(request, timeout=0):
        raise urllib.error.HTTPError(API_URL, 429, "rate limited", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    response = urllib_post(API_URL, {}, {})
    assert response.status == 429


def test_worker_cancel_during_backoff_stops_retries(make_config):
    calls = []

    def fake_post(url, headers, payload, timeout=60):
        calls.append(1)
        return HttpResponse(429, [])

    worker = None

    def fake_sleep(seconds):
        worker.cancel()  # user pressed Stop while waiting to retry

    worker = make_worker(make_config, fake_post, sleep=fake_sleep)
    worker.start_request("CTX", [], "q")

    assert len(calls) == 1  # no second attempt after cancel
    assert worker.requestFinished.emissions == []
    assert worker.errorOccurred.emissions == []


def test_worker_streaming_error_is_redacted(make_config):
    def fake_post(url, headers, payload, timeout=60):
        def lines():
            yield sse_line("partial")
            raise OSError(f"boom {FAKE_KEY}")

        return HttpResponse(200, lines())

    worker = make_worker(make_config, fake_post)
    worker.start_request("CTX", [], "q")

    assert [args[0] for args in worker.tokenReceived.emissions] == ["partial"]
    message = worker.errorOccurred.emissions[0][0]
    assert "Streaming from Mistral failed" in message
    assert FAKE_KEY not in message
    assert "***redacted***" in message
    assert worker.requestFinished.emissions == []


# ---------------------------------------------------------------------------
# Coverage addition: cancellation after the stream loop (api.py:445)
# ---------------------------------------------------------------------------


def test_worker_cancel_on_last_chunk_skips_request_finished(make_config):
    """A tokenReceived slot that cancels on the final chunk: the [DONE] line
    then ends the stream loop normally, so it is the post-loop cancelled
    check (not the in-loop one) that must suppress requestFinished."""
    if api_module.QT_AVAILABLE:
        pytest.skip("requires the synchronous stub signals outside Anki")

    def fake_post(url, headers, payload, timeout=60):
        return HttpResponse(200, [sse_line("only chunk"), b"data: [DONE]"])

    worker = make_worker(make_config, fake_post)
    worker.tokenReceived.connect(lambda text: worker.cancel())
    worker.start_request("CTX", [], "q")

    # The final chunk was still delivered...
    emitted = [args[0] for args in worker.tokenReceived.emissions]
    assert emitted == ["only chunk"]
    # ...but the finish signal never fires and no error is reported.
    assert worker.requestFinished.emissions == []
    assert worker.errorOccurred.emissions == []
