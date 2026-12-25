"""SQLite persistence for Mistral Tutor (design doc section 2.5 / R1, R3, R4).

Three store classes with different keys and lifecycles, plus their data
records, matching the class diagram:

- ChatHistoryStorage: per-card chat history, keyed by card ID (R1).
- ExplainStorage:    stored Explain outputs, keyed by card ID + side (R3).
- SourceCache:       chunked source text, keyed by file hash (R4).

This module is deliberately free of Anki imports so it can be unit-tested
outside Anki. All stores take the database path in their constructor; the
entry point points them at one shared database file inside the add-on
folder.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id    INTEGER NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_history_card
    ON chat_history (card_id, id);

CREATE TABLE IF NOT EXISTS explanations (
    card_id    INTEGER NOT NULL,
    side       TEXT NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (card_id, side)
);

CREATE TABLE IF NOT EXISTS source_files (
    file_hash  TEXT PRIMARY KEY,
    path       TEXT NOT NULL,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_chunks (
    file_hash   TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    file_name   TEXT NOT NULL,
    section     TEXT NOT NULL,
    text        TEXT NOT NULL,
    PRIMARY KEY (file_hash, chunk_index),
    FOREIGN KEY (file_hash) REFERENCES source_files (file_hash)
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def sha256_file(path: str) -> str:
    """Content hash of a file; used as the source-cache key (R4)."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class ChatMessage:
    """One chat message; role is 'user' or 'assistant'."""

    role: str
    content: str


@dataclass
class StoredExplanation:
    """A stored Explain output for one card and side (R3)."""

    card_id: int
    side: str
    text: str
    created_at: str = field(default_factory=_now_iso)


@dataclass
class CachedChunk:
    """A chunk of source text as stored in the cache (no retrieval score)."""

    file_name: str
    section: str
    text: str


class ChatHistoryStorage:
    """Per-card conversation persistence, keyed by card ID (R1).

    Reversed and cloze variants of the same note have different card IDs,
    so they keep separate conversations.
    """

    def __init__(self, db_path: str):
        self.db_path = db_path

    def load(self, card_id: int, max_turns: int) -> List[ChatMessage]:
        """Return the stored conversation, oldest first.

        ``max_turns`` bounds the replayed history: one turn is one exchange
        (a user message plus its assistant reply), so at most
        ``max_turns * 2`` messages are returned (design doc section 5).
        ``max_turns <= 0`` returns an empty history.
        """
        if max_turns <= 0:
            return []
        with _connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT role, content FROM (
                    SELECT id, role, content FROM chat_history
                    WHERE card_id = ? ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
                """,
                (card_id, max_turns * 2),
            ).fetchall()
        return [ChatMessage(role=role, content=content) for role, content in rows]

    def append(self, card_id: int, message: ChatMessage) -> None:
        with _connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO chat_history (card_id, role, content, created_at)"
                " VALUES (?, ?, ?, ?)",
                (card_id, message.role, message.content, _now_iso()),
            )

    def clear(self, card_id: int) -> None:
        """Clear only the chat conversation; never touches explanations (R3)."""
        with _connect(self.db_path) as conn:
            conn.execute("DELETE FROM chat_history WHERE card_id = ?", (card_id,))


class ExplainStorage:
    """Stored Explain outputs, keyed by card ID + side (R3, section 9.5).

    An explanation is generated once via the API and then served from here
    on every later press, without any API call. A ``put`` for an existing
    (card_id, side) pair overwrites the stored copy (Regenerate).
    """

    def __init__(self, db_path: str):
        self.db_path = db_path

    def get(self, card_id: int, side: str) -> Optional[StoredExplanation]:
        with _connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT card_id, side, text, created_at FROM explanations"
                " WHERE card_id = ? AND side = ?",
                (card_id, side),
            ).fetchone()
        if row is None:
            return None
        return StoredExplanation(card_id=row[0], side=row[1], text=row[2], created_at=row[3])

    def put(self, card_id: int, side: str, text: str) -> StoredExplanation:
        explanation = StoredExplanation(card_id=card_id, side=side, text=text)
        with _connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO explanations (card_id, side, text, created_at)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT (card_id, side)"
                " DO UPDATE SET text = excluded.text, created_at = excluded.created_at",
                (card_id, side, text, explanation.created_at),
            )
        return explanation


class SourceCache:
    """Chunked source text keyed by file content hash (R4).

    Re-indexing only happens when a file changes: a changed file produces a
    different hash, and ``is_stale`` detects that by re-hashing the file at
    its stored path.
    """

    def __init__(self, db_path: str):
        self.db_path = db_path

    def get(self, file_hash: str) -> List[CachedChunk]:
        with _connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT file_name, section, text FROM source_chunks"
                " WHERE file_hash = ? ORDER BY chunk_index",
                (file_hash,),
            ).fetchall()
        return [CachedChunk(file_name=r[0], section=r[1], text=r[2]) for r in rows]

    def put(self, file_hash: str, path: str, chunks: List[CachedChunk]) -> None:
        """Store the chunks of one file. Replaces any previous entry for the
        same hash."""
        with _connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO source_files (file_hash, path, indexed_at) VALUES (?, ?, ?)"
                " ON CONFLICT (file_hash) DO UPDATE SET path = excluded.path,"
                " indexed_at = excluded.indexed_at",
                (file_hash, os.path.abspath(path), _now_iso()),
            )
            conn.execute("DELETE FROM source_chunks WHERE file_hash = ?", (file_hash,))
            conn.executemany(
                "INSERT INTO source_chunks"
                " (file_hash, chunk_index, file_name, section, text)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (file_hash, index, chunk.file_name, chunk.section, chunk.text)
                    for index, chunk in enumerate(chunks)
                ],
            )

    def is_stale(self, file_hash: str) -> bool:
        """True when the file behind ``file_hash`` changed, moved, disappeared,
        or is unknown to the cache."""
        with _connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT path FROM source_files WHERE file_hash = ?", (file_hash,)
            ).fetchone()
        if row is None:
            return True
        path = row[0]
        if not os.path.isfile(path):
            return True
        try:
            return sha256_file(path) != file_hash
        except OSError:
            return True

    def indexed_files(self) -> List[Tuple[str, str]]:
        """Return [(path, file_hash), ...] for everything in the cache."""
        with _connect(self.db_path) as conn:
            rows = conn.execute("SELECT path, file_hash FROM source_files").fetchall()
        return [(row[0], row[1]) for row in rows]

    def all_chunks(self) -> List[CachedChunk]:
        """All cached chunks across all files (used by retrieval)."""
        with _connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT file_name, section, text FROM source_chunks"
                " ORDER BY file_hash, chunk_index"
            ).fetchall()
        return [CachedChunk(file_name=r[0], section=r[1], text=r[2]) for r in rows]
