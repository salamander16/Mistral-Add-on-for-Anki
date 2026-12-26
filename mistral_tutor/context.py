"""Context builder: assembles the CONTEXT block sent with every API call.

Key rules implemented here:

- Cloze safety: uses Anki's *rendered* ``card.question()`` /
  ``card.answer()``, never raw note fields, so a hidden cloze deletion
  appears as ``[...]`` and the answer is never leaked before it is revealed.
- Back only after reveal: ``card_back`` is only filled when
  ``side == Side.ANSWER``.
- HTML is stripped with ``anki.utils.stripHTMLMedia`` when running inside
  Anki, with a stdlib fallback so this module stays importable and testable
  outside Anki.

The builder is duck-typed against the Anki ``Card``/``Note`` API so tests
can use fakes; the only Anki import is the guarded ``stripHTMLMedia``.
"""

from __future__ import annotations

import html
import importlib
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, List, Optional, Sequence

from .sources import SourceExcerpt, SourceIndex


def _load_anki_strip_html_media(import_module=importlib.import_module):
    """Import Anki's HTML stripper, preferring the current name
    ``strip_html_media`` (``stripHTMLMedia`` is deprecated since Anki
    26.11). Returns None outside Anki."""
    for name in ("strip_html_media", "stripHTMLMedia"):
        try:
            module = import_module("anki.utils")
        except ImportError:
            return None
        fn = getattr(module, name, None)
        if fn is not None:
            return fn
    return None


_anki_strip_html_media = _load_anki_strip_html_media()


class Side(str, Enum):
    """Which side of the card the reviewer is looking at."""

    QUESTION = "question"
    ANSWER = "answer"


# ---------------------------------------------------------------------------
# HTML stripping
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_RE = re.compile(r"<(br|/p|/div|/li|/tr|/h[1-6])\b[^>]*>", re.IGNORECASE)
_SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.IGNORECASE | re.DOTALL)
_MEDIA_RE = re.compile(r"<(img|svg|video|audio|object|embed)\b[^>]*>", re.IGNORECASE)


def strip_html(html_text: str) -> str:
    """Strip Anki's HTML from a rendered card side.

    Uses Anki's own stripper inside Anki (``strip_html_media``, formerly
    ``stripHTMLMedia``); falls back to a stdlib regex-based stripper
    outside Anki.
    """
    if not html_text:
        return ""
    if _anki_strip_html_media is not None:
        return _anki_strip_html_media(html_text).strip()
    text = _SCRIPT_RE.sub(" ", html_text)
    text = _MEDIA_RE.sub(" ", text)
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


# ---------------------------------------------------------------------------
# ContextBlock: the CONTEXT payload (data carrier, re-sent with every call)
# ---------------------------------------------------------------------------


@dataclass
class ContextBlock:
    side: Side
    card_front: str
    card_back: Optional[str]  # only filled after the answer is revealed
    deck_path: str
    tags: List[str] = field(default_factory=list)
    note_type: str = ""
    is_cloze: bool = False
    source_files: List[str] = field(default_factory=list)
    source_excerpts: List[SourceExcerpt] = field(default_factory=list)

    def render(self) -> str:
        """Render the CONTEXT block as text (appended as a second system
        message after the static system prompt)."""
        lines: List[str] = []
        lines.append(f"DECK: {self.deck_path or 'unknown'}")
        lines.append(f"TAGS: {', '.join(self.tags) if self.tags else 'none'}")
        note_type = self.note_type or "unknown"
        if self.is_cloze:
            note_type += " (cloze deletion; hidden text is the answer being tested)"
        lines.append(f"NOTE TYPE: {note_type}")
        lines.append(f"SIDE: {self.side.value}")
        lines.append("")
        lines.append("CARD FRONT:")
        lines.append(self.card_front)
        if self.side is Side.ANSWER and self.card_back:
            lines.append("")
            lines.append("CARD BACK:")
            lines.append(self.card_back)
        lines.append("")
        lines.append("SOURCE FILES:")
        if self.source_files:
            for name in self.source_files:
                lines.append(f"- {name}")
        else:
            lines.append("none")
        lines.append("")
        lines.append("SOURCE EXCERPTS:")
        if self.source_excerpts:
            for excerpt in self.source_excerpts:
                lines.append(f"[{excerpt.file_name}, {excerpt.section}]")
                lines.append(excerpt.text)
                lines.append("")
        else:
            lines.append("none")
        return "\n".join(lines).strip()


@dataclass
class CardSnapshot:
    """Plain card data captured on Anki's GUI thread.

    No Anki Card/Note objects cross into the worker thread. Source paths are
    included so indexing and retrieval can happen later in the background.
    """

    side: Side
    card_front: str
    card_back: Optional[str]
    deck_path: str
    tags: List[str]
    note_type: str
    is_cloze: bool
    source_paths: List[str]
    source_files: List[str]


# ---------------------------------------------------------------------------
# ContextBuilder
# ---------------------------------------------------------------------------


def _note_type_info(note) -> tuple[str, bool]:
    """Return (note type name, is_cloze) for an Anki Note (duck-typed)."""
    note_type = None
    try:
        note_type = note.note_type()
    except Exception:
        note_type = None
    if note_type is None:
        return "", False
    name = ""
    is_cloze = False
    if isinstance(note_type, dict):
        name = str(note_type.get("name", ""))
        # Anki model 'type': 0 = standard, 1 = cloze.
        is_cloze = note_type.get("type") == 1
    else:
        name = str(getattr(note_type, "name", "") or "")
        is_cloze = bool(getattr(note_type, "is_cloze", False))
    if not is_cloze and "cloze" in name.lower():
        is_cloze = True
    return name, is_cloze


def _note_field(note, field_name: str) -> str:
    """Read a note field by name (Anki Note supports note[name]); empty
    string when the field does not exist."""
    if not field_name:
        return ""
    try:
        value = note[field_name]
    except Exception:
        return ""
    return str(value) if value is not None else ""


class ContextBuilder:
    """Builds the ContextBlock for every API call."""

    def __init__(
        self,
        config,
        source_index: Optional[SourceIndex],
        deck_name_resolver: Optional[Callable[[object], str]] = None,
    ):
        self.config = config
        self.source_index = source_index
        # In Anki: lambda card: mw.col.decks.name(card.did)
        self._deck_name_resolver = deck_name_resolver or (lambda card: "")

    # -- source file resolution -----------------------------------------------

    def resolve_source_files(self, note, deck_path: str) -> List[str]:
        """Resolve the source paths for one card, as a fallback chain:

        1. Card level: entries in the note's source field (``Sources`` by
           default). Entries may be files OR directories; absolute and ``~``
           paths work on their own, relative ones resolve against the deck
           folder. When at least one entry resolves, only those are used.
        2. Deck level: the nearest mapped ancestor folder (hierarchical
           deck lookup), used when the card has no resolvable entries.

        Returns the resolved files/directories, or [] when nothing resolves.
        """
        folder = self.config.resolve_deck_folder(deck_path)
        raw = _note_field(note, self.config.note_source_field)
        if raw.strip():
            # Tolerate generator-written HTML (e.g. <br>-joined citations):
            # strip tags, then split entries on commas and newlines.
            raw = strip_html(raw)
            resolved: List[str] = []
            for entry in re.split(r"[,\n]", raw):
                entry = entry.strip()
                if not entry:
                    continue
                path = os.path.expanduser(entry)
                if not os.path.isabs(path):
                    if not folder:
                        continue  # relative entries need a deck folder
                    path = os.path.join(folder, path)
                path = os.path.normpath(path)
                if os.path.isfile(path) or os.path.isdir(path):
                    resolved.append(path)
            if resolved:
                return resolved
        return [folder] if folder else []

    # -- context block assembly ----------------------------------------------

    def snapshot_card(self, card, side: Side) -> CardSnapshot:
        """Capture Anki objects as plain data on the GUI thread.

        Rendered sides are used, never raw note fields (cloze safety). The
        returned snapshot contains no Card/Note references and is safe to
        pass to a background worker.
        """
        card_front = strip_html(card.question())
        card_back = strip_html(card.answer()) if side is Side.ANSWER else None

        note = card.note()
        tags = list(getattr(note, "tags", []) or [])
        note_type_name, is_cloze = _note_type_info(note)
        deck_path = self._deck_name_resolver(card) or ""
        source_paths = self.resolve_source_files(note, deck_path)
        source_files = [os.path.basename(os.path.normpath(p)) for p in source_paths]
        return CardSnapshot(
            side=side,
            card_front=card_front,
            card_back=card_back,
            deck_path=deck_path,
            tags=tags,
            note_type=note_type_name,
            is_cloze=is_cloze,
            source_paths=source_paths,
            source_files=source_files,
        )

    def build_from_snapshot(
        self,
        snapshot: CardSnapshot,
        question_text: str = "",
    ) -> ContextBlock:
        """Index sources and assemble a ContextBlock from plain card data.

        Retrieval is scoped to the resolved source paths: the card's own
        linked files/directories when present, else the nearest mapped deck
        folder. This method performs file and SQLite work and is intended to
        run in the request worker, not on Anki's GUI thread.
        """
        excerpts: List[SourceExcerpt] = []
        if self.source_index is not None and snapshot.source_paths:
            self.source_index.index_paths(snapshot.source_paths)
            retrieval_query = question_text or snapshot.card_front
            excerpts = self.source_index.search(
                retrieval_query,
                paths=snapshot.source_paths,
                max_tokens=getattr(self.config, "max_source_tokens", 6000),
            )

        return ContextBlock(
            side=snapshot.side,
            card_front=snapshot.card_front,
            card_back=snapshot.card_back,
            deck_path=snapshot.deck_path,
            tags=snapshot.tags,
            note_type=snapshot.note_type,
            is_cloze=snapshot.is_cloze,
            source_files=snapshot.source_files,
            source_excerpts=excerpts,
        )

    def build_context_block(
        self,
        card,
        side: Side,
        question_text: str = "",
    ) -> ContextBlock:
        """Synchronous compatibility wrapper for tests and existing callers.

        The addon itself uses ``snapshot_card`` on the GUI thread followed by
        ``build_from_snapshot`` in the worker.
        """
        snapshot = self.snapshot_card(card, side)
        return self.build_from_snapshot(snapshot, question_text=question_text)
