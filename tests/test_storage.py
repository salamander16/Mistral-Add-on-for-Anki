"""Tests for storage.py: chat history, explain storage, source cache."""

import os

from mistral_tutor.storage import (
    CachedChunk,
    ChatHistoryStorage,
    ChatMessage,
    ExplainStorage,
    SourceCache,
    sha256_file,
)


# ---------------------------------------------------------------------------
# ChatHistoryStorage
# ---------------------------------------------------------------------------


def test_chat_append_and_load_roundtrip(db_path):
    storage = ChatHistoryStorage(db_path)
    storage.append(1, ChatMessage("user", "what is backprop?"))
    storage.append(1, ChatMessage("assistant", "backprop is..."))
    storage.append(1, ChatMessage("user", "why?"))

    messages = storage.load(1, max_turns=6)
    assert [(m.role, m.content) for m in messages] == [
        ("user", "what is backprop?"),
        ("assistant", "backprop is..."),
        ("user", "why?"),
    ]


def test_chat_load_bounds_history_by_max_turns(db_path):
    storage = ChatHistoryStorage(db_path)
    for i in range(6):  # 3 exchanges
        storage.append(1, ChatMessage("user" if i % 2 == 0 else "assistant", f"m{i}"))

    # max_turns=2 -> last 2 exchanges = last 4 messages, oldest first.
    messages = storage.load(1, max_turns=2)
    assert [m.content for m in messages] == ["m2", "m3", "m4", "m5"]

    assert storage.load(1, max_turns=0) == []
    assert storage.load(1, max_turns=-3) == []


def test_chat_history_is_per_card(db_path):
    storage = ChatHistoryStorage(db_path)
    storage.append(1, ChatMessage("user", "card one"))
    storage.append(2, ChatMessage("user", "card two"))

    assert [m.content for m in storage.load(1, 6)] == ["card one"]
    assert [m.content for m in storage.load(2, 6)] == ["card two"]
    assert storage.load(999, 6) == []


def test_chat_clear_only_clears_that_card(db_path):
    storage = ChatHistoryStorage(db_path)
    storage.append(1, ChatMessage("user", "a"))
    storage.append(2, ChatMessage("user", "b"))

    storage.clear(1)

    assert storage.load(1, 6) == []
    assert [m.content for m in storage.load(2, 6)] == ["b"]


# ---------------------------------------------------------------------------
# ExplainStorage
# ---------------------------------------------------------------------------


def test_explain_put_get_roundtrip(db_path):
    storage = ExplainStorage(db_path)
    assert storage.get(1, "question") is None

    stored = storage.put(1, "question", "explain text")
    assert stored.card_id == 1
    assert stored.side == "question"
    assert stored.created_at

    loaded = storage.get(1, "question")
    assert loaded is not None
    assert loaded.text == "explain text"


def test_explain_is_keyed_by_card_and_side(db_path):
    storage = ExplainStorage(db_path)
    storage.put(1, "question", "q text")
    storage.put(1, "answer", "a text")
    storage.put(2, "question", "other card")

    assert storage.get(1, "question").text == "q text"
    assert storage.get(1, "answer").text == "a text"
    assert storage.get(2, "question").text == "other card"
    assert storage.get(2, "answer") is None


def test_explain_put_overwrites_for_regenerate(db_path):
    storage = ExplainStorage(db_path)
    storage.put(1, "question", "old text")
    storage.put(1, "question", "new text")

    assert storage.get(1, "question").text == "new text"


def test_explain_survives_chat_clear(db_path):
    """The Clear button only clears the chat, never explanations."""
    history = ChatHistoryStorage(db_path)
    explains = ExplainStorage(db_path)
    history.append(1, ChatMessage("user", "hi"))
    explains.put(1, "question", "keep me")

    history.clear(1)

    assert history.load(1, 6) == []
    assert explains.get(1, "question").text == "keep me"


# ---------------------------------------------------------------------------
# SourceCache
# ---------------------------------------------------------------------------


def test_source_cache_put_get_roundtrip(db_path, tmp_path):
    cache = SourceCache(db_path)
    source = tmp_path / "course.md"
    source.write_text("hello world", encoding="utf-8")
    file_hash = sha256_file(str(source))
    chunks = [
        CachedChunk("course.md", "main", "hello world"),
        CachedChunk("course.md", "section 2", "more text"),
    ]

    cache.put(file_hash, str(source), chunks)

    loaded = cache.get(file_hash)
    assert [(c.file_name, c.section, c.text) for c in loaded] == [
        ("course.md", "main", "hello world"),
        ("course.md", "section 2", "more text"),
    ]
    # Chunks carry their source path so retrieval can scope to a folder.
    assert {c.path for c in loaded} == {os.path.abspath(str(source))}
    assert cache.get("nonexistent-hash") == []
    assert (os.path.abspath(str(source)), file_hash) in cache.indexed_files()


def test_source_cache_is_stale_detects_changes(db_path, tmp_path):
    cache = SourceCache(db_path)
    source = tmp_path / "course.md"
    source.write_text("version 1", encoding="utf-8")
    hash_v1 = sha256_file(str(source))
    cache.put(hash_v1, str(source), [CachedChunk("course.md", "main", "version 1")])

    # Unchanged file: not stale.
    assert cache.is_stale(hash_v1) is False

    # Changed file: the old hash is stale, the new hash is unknown.
    source.write_text("version 2", encoding="utf-8")
    assert cache.is_stale(hash_v1) is True
    hash_v2 = sha256_file(str(source))
    assert cache.is_stale(hash_v2) is True  # not indexed yet
    assert cache.get(hash_v2) == []

    # Unknown hash and missing file are stale.
    assert cache.is_stale("nope") is True
    source.unlink()
    assert cache.is_stale(hash_v1) is True


def test_source_cache_all_chunks(db_path, tmp_path):
    cache = SourceCache(db_path)
    for name in ("a.md", "b.md"):
        source = tmp_path / name
        source.write_text(f"text of {name}", encoding="utf-8")
        cache.put(
            sha256_file(str(source)),
            str(source),
            [CachedChunk(name, "main", f"text of {name}")],
        )

    all_chunks = cache.all_chunks()
    assert len(all_chunks) == 2
    assert {c.file_name for c in all_chunks} == {"a.md", "b.md"}
    assert {c.path for c in all_chunks} == {
        os.path.abspath(str(tmp_path / "a.md")),
        os.path.abspath(str(tmp_path / "b.md")),
    }


def test_source_cache_is_stale_on_read_error(db_path, tmp_path, monkeypatch):
    cache = SourceCache(db_path)
    source = tmp_path / "f.md"
    source.write_text("text", encoding="utf-8")
    file_hash = sha256_file(str(source))
    cache.put(file_hash, str(source), [CachedChunk("f.md", "main", "text")])

    def raise_oserror(path):
        raise OSError("permission denied")

    monkeypatch.setattr("mistral_tutor.storage.sha256_file", raise_oserror)
    assert cache.is_stale(file_hash) is True


# ---------------------------------------------------------------------------
# _connect: transaction handling (commit on success, rollback + close on error)
# ---------------------------------------------------------------------------


def test_connect_commits_on_success(db_path):
    import sqlite3

    from mistral_tutor import storage

    with storage._connect(db_path) as conn:
        conn.execute(
            "INSERT INTO chat_history (card_id, role, content, created_at)"
            " VALUES (1, 'user', 'persisted', 't')"
        )
    # Committed: visible from a fresh connection.
    with storage._connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM chat_history").fetchone()[0]
    assert count == 1


def test_connect_rolls_back_and_reraises_on_error(db_path):
    import sqlite3

    import pytest

    from mistral_tutor import storage

    with pytest.raises(sqlite3.IntegrityError):
        with storage._connect(db_path) as conn:
            conn.execute(
                "INSERT INTO chat_history (card_id, role, content, created_at)"
                " VALUES (1, 'user', 'first', 't')"
            )
            # content is NOT NULL: this violates the constraint mid-transaction.
            conn.execute(
                "INSERT INTO chat_history (card_id, role, content, created_at)"
                " VALUES (1, 'user', NULL, 't')"
            )

    # Rolled back: neither insert persisted.
    with storage._connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM chat_history").fetchone()[0]
    assert count == 0


def test_connect_reapplies_schema_if_database_file_removed(db_path):
    import os

    from mistral_tutor import storage

    with storage._connect(db_path) as conn:
        conn.execute(
            "INSERT INTO chat_history (card_id, role, content, created_at)"
            " VALUES (1, 'user', 'x', 't')"
        )
    # Simulate the database file being deleted underneath the add-on: the next
    # connection must re-apply the schema rather than fail on a missing table.
    os.remove(db_path)
    storage._schema_initialized.discard(db_path)
    with storage._connect(db_path) as conn:
        conn.execute(
            "INSERT INTO chat_history (card_id, role, content, created_at)"
            " VALUES (2, 'user', 'y', 't')"
        )
    with storage._connect(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM chat_history").fetchone()[0]
    assert count == 1
