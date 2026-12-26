"""Source index: extract, chunk, cache and retrieve text from course files.

Supported formats: PDF (pypdf, pure Python), PowerPoint and Word (stdlib
OOXML parsing — no third-party dependency), Markdown and plain text.
pypdf is imported lazily inside the PDF extractor so this module imports
fine without it (Anki vendors the wheel in ``vendor/``; tests run without
it). Word/PowerPoint need no vendored wheels at all, which keeps the
add-on working on every operating system.

Image-only files (scanned PDFs, photo slides) yield no text and are
skipped in v1 (OCR is deferred).

Retrieval is phase 1: cheap offline keyword-overlap scoring. Semantic
retrieval via Mistral embeddings is a phase-2 option.
"""

from __future__ import annotations

import os
import re
import zipfile
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple, Type

from .storage import CachedChunk, SourceCache, sha256_file

# ---------------------------------------------------------------------------
# Data records
# ---------------------------------------------------------------------------


@dataclass
class SourceExcerpt(CachedChunk):
    """A retrieved passage with its citation label and retrieval score."""

    score: float = 0.0


class ExtractorUnavailable(Exception):
    """Raised when an extractor's third-party library is not installed."""


# ---------------------------------------------------------------------------
# Token estimation (approximation; no tokenizer dependency)
# ---------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Rough token estimate used for chunking and budgets.

    Approximates tokens as whitespace-separated words. This is deliberately
    simple and dependency-free; it slightly over-estimates for prose with
    punctuation, which is safe for budgeting.
    """
    return len(text.split())


# ---------------------------------------------------------------------------
# File extractors (FileExtractor hierarchy)
# ---------------------------------------------------------------------------


class FileExtractor(ABC):
    """Abstract base: one implementation per format family."""

    extensions: Tuple[str, ...] = ()

    @abstractmethod
    def extract_text(self, path: str) -> str:
        """Extract all plain text from the file."""

    def extract_sections(self, path: str) -> List[Tuple[str, str]]:
        """Extract text as (section label, text) pairs for citation labels.

        The default implementation returns a single "main" section;
        subclasses override this to provide page/slide/heading labels.
        """
        text = self.extract_text(path)
        return [("main", text)] if text.strip() else []


class PlainTextExtractor(FileExtractor):
    """Markdown and plain text (stdlib only). Sections follow Markdown
    headings; files without headings get a single "main" section."""

    extensions = (".md", ".txt")

    _HEADING_RE = re.compile(r"^#{1,6}\s+(.*)$")

    def extract_text(self, path: str) -> str:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()

    def extract_sections(self, path: str) -> List[Tuple[str, str]]:
        text = self.extract_text(path)
        sections: List[Tuple[str, str]] = []
        current_title = "main"
        current_lines: List[str] = []

        def flush() -> None:
            body = "\n".join(current_lines).strip()
            if body:
                sections.append((current_title, body))

        for line in text.splitlines():
            heading = self._HEADING_RE.match(line)
            if heading:
                flush()
                current_title = heading.group(1).strip() or "main"
                current_lines = []
            else:
                current_lines.append(line)
        flush()
        return sections


class PdfExtractor(FileExtractor):
    """Text-based PDFs via pypdf. One section per page ("p. N").
    Image-only pages yield no text and are skipped by the indexer."""

    extensions = (".pdf",)

    def _reader(self, path: str):
        try:
            from pypdf import PdfReader
        except ImportError as exc:  # pragma: no cover - depends on env
            raise ExtractorUnavailable(
                "pypdf is not installed; vendor it in mistral_tutor/vendor/"
            ) from exc
        return PdfReader(path)

    def extract_sections(self, path: str) -> List[Tuple[str, str]]:
        reader = self._reader(path)
        sections = []
        for index, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                sections.append((f"p. {index}", text))
        return sections

    def extract_text(self, path: str) -> str:
        return "\n\n".join(text for _, text in self.extract_sections(path))


# OOXML namespaces (Word/PowerPoint files are ZIP archives of XML, so the
# standard library parses them on any OS without third-party wheels).
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_P_NS = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"

_PPTX_SLIDE_RE = re.compile(r"ppt/slides/slide(\d+)\.xml$")


def _pptx_slide_paths(archive: zipfile.ZipFile) -> List[str]:
    """Slide part names in presentation order.

    The order comes from ppt/presentation.xml + its relationships (the
    filename number is not authoritative); falls back to numeric filename
    order when the presentation parts are missing."""
    names = [n for n in archive.namelist() if _PPTX_SLIDE_RE.match(n)]
    by_number = sorted(names, key=lambda n: int(_PPTX_SLIDE_RE.match(n).group(1)))
    try:
        with archive.open("ppt/presentation.xml") as handle:
            pres_root = ET.parse(handle).getroot()
        with archive.open("ppt/_rels/presentation.xml.rels") as handle:
            rels_root = ET.parse(handle).getroot()
    except KeyError:
        return by_number
    targets: Dict[str, str] = {}
    for rel in rels_root.findall(f"{_PKG_REL_NS}Relationship"):
        target = (rel.get("Target") or "").lstrip("/")
        if target and not target.startswith("ppt/"):
            target = "ppt/" + target
        targets[rel.get("Id") or ""] = target
    ordered: List[str] = []
    for sld_id in pres_root.iter(f"{_P_NS}sldId"):
        target = targets.get(sld_id.get(f"{_R_NS}id") or "")
        if target in names:
            ordered.append(target)
    ordered.extend(n for n in by_number if n not in ordered)
    return ordered


def _pptx_slide_text(archive: zipfile.ZipFile, slide_path: str) -> str:
    """All shape text of one slide: paragraphs joined by newlines, shapes
    joined by newlines (mirrors python-pptx text_frame.text)."""
    with archive.open(slide_path) as handle:
        root = ET.parse(handle).getroot()
    sp_tree = root.find(f"{_P_NS}cSld/{_P_NS}spTree")
    if sp_tree is None:
        return ""
    texts: List[str] = []
    for shape in sp_tree.findall(f"{_P_NS}sp"):
        tx_body = shape.find(f"{_P_NS}txBody")
        if tx_body is None:
            continue
        paragraphs = [
            "".join(t.text or "" for t in para.iter(f"{_A_NS}t"))
            for para in tx_body.findall(f"{_A_NS}p")
        ]
        texts.append("\n".join(paragraphs))
    return "\n".join(t for t in texts if t and t.strip()).strip()


class PptxExtractor(FileExtractor):
    """PowerPoint via stdlib OOXML parsing (zipfile + ElementTree): no
    third-party dependency, so it works on every operating system with
    Anki's bundled Python alone. One section per slide ("slide N"), in
    presentation order; text-less slides are skipped but keep their number."""

    extensions = (".pptx",)

    def extract_sections(self, path: str) -> List[Tuple[str, str]]:
        sections: List[Tuple[str, str]] = []
        with zipfile.ZipFile(path) as archive:
            for index, slide_path in enumerate(_pptx_slide_paths(archive), start=1):
                text = _pptx_slide_text(archive, slide_path)
                if text:
                    sections.append((f"slide {index}", text))
        return sections

    def extract_text(self, path: str) -> str:
        return "\n\n".join(text for _, text in self.extract_sections(path))


def _docx_heading_names(archive: zipfile.ZipFile) -> Dict[str, str]:
    """Map styleId -> style name from word/styles.xml.

    Resolving names (not raw styleIds) keeps heading detection working for
    localized Word versions, whose styleIds can be translated while the
    built-in name stays "heading N"."""
    try:
        with archive.open("word/styles.xml") as handle:
            root = ET.parse(handle).getroot()
    except KeyError:
        return {}
    names: Dict[str, str] = {}
    for style in root.findall(f"{_W_NS}style"):
        style_id = style.get(f"{_W_NS}styleId") or ""
        name_el = style.find(f"{_W_NS}name")
        if style_id and name_el is not None:
            names[style_id] = name_el.get(f"{_W_NS}val") or ""
    return names


def _docx_paragraphs(archive: zipfile.ZipFile) -> List[Tuple[str, str]]:
    """(styleId, text) for each top-level body paragraph, like
    python-docx's document.paragraphs (table text is not included)."""
    with archive.open("word/document.xml") as handle:
        root = ET.parse(handle).getroot()
    body = root.find(f"{_W_NS}body")
    if body is None:
        return []
    paragraphs: List[Tuple[str, str]] = []
    for para in body.findall(f"{_W_NS}p"):
        style_id = ""
        ppr = para.find(f"{_W_NS}pPr")
        if ppr is not None:
            pstyle = ppr.find(f"{_W_NS}pStyle")
            if pstyle is not None:
                style_id = pstyle.get(f"{_W_NS}val") or ""
        text = "".join(t.text or "" for t in para.iter(f"{_W_NS}t"))
        paragraphs.append((style_id, text))
    return paragraphs


class DocxExtractor(FileExtractor):
    """Word documents via stdlib OOXML parsing (zipfile + ElementTree): no
    third-party dependency, so it works on every operating system. Sections
    follow Heading styles (names resolved via styles.xml)."""

    extensions = (".docx",)

    def extract_sections(self, path: str) -> List[Tuple[str, str]]:
        with zipfile.ZipFile(path) as archive:
            heading_names = _docx_heading_names(archive)
            sections: List[Tuple[str, str]] = []
            current_title = "main"
            current_lines: List[str] = []

            def flush() -> None:
                body = "\n".join(current_lines).strip()
                if body:
                    sections.append((current_title, body))

            for style_id, text in _docx_paragraphs(archive):
                style_name = heading_names.get(style_id, style_id)
                if style_name.lower().startswith("heading"):
                    flush()
                    current_title = text.strip() or "main"
                    current_lines = []
                else:
                    current_lines.append(text)
            flush()
        return sections

    def extract_text(self, path: str) -> str:
        return "\n\n".join(text for _, text in self.extract_sections(path))


EXTRACTOR_REGISTRY: Dict[str, Type[FileExtractor]] = {
    ext: cls
    for cls in (PdfExtractor, PptxExtractor, DocxExtractor, PlainTextExtractor)
    for ext in cls.extensions
}


def extractor_for(path: str) -> Optional[FileExtractor]:
    """Return an extractor instance for ``path``, or None if the extension
    is unsupported."""
    ext = os.path.splitext(path)[1].lower()
    cls = EXTRACTOR_REGISTRY.get(ext)
    return cls() if cls is not None else None


# ---------------------------------------------------------------------------
# Chunking (~1,000-token passages)
# ---------------------------------------------------------------------------

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def chunk_sections(
    sections: Sequence[Tuple[str, str]],
    file_name: str,
    max_tokens: int = 1000,
) -> List[CachedChunk]:
    """Pack extracted sections into chunks of at most ~``max_tokens``
    estimated tokens. Oversized paragraphs are split on sentence
    boundaries, then hard-split on words as a last resort."""
    chunks: List[CachedChunk] = []
    for section, text in sections:
        for piece in _split_oversized(text, max_tokens):
            chunks.append(CachedChunk(file_name=file_name, section=section, text=piece))
    # Pack consecutive small pieces from the same section into full chunks.
    packed: List[CachedChunk] = []
    buffer = ""
    buffer_section: Optional[str] = None
    buffer_file = file_name
    for chunk in chunks:
        if buffer and buffer_section == chunk.section:
            candidate = buffer + "\n\n" + chunk.text
            if estimate_tokens(candidate) <= max_tokens:
                buffer = candidate
                continue
        if buffer:
            # Section changed or buffer full: flush before starting anew.
            packed.append(CachedChunk(buffer_file, buffer_section or "main", buffer))
        buffer_section = chunk.section
        buffer_file = chunk.file_name
        buffer = chunk.text
    if buffer:
        packed.append(CachedChunk(buffer_file, buffer_section or "main", buffer))
    return packed


def _split_oversized(text: str, max_tokens: int) -> List[str]:
    """Split one section text into pieces each within the token budget."""
    pieces: List[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if estimate_tokens(paragraph) <= max_tokens:
            pieces.append(paragraph)
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(paragraph):
            if not sentence:
                continue
            if estimate_tokens(sentence) <= max_tokens:
                pieces.append(sentence)
            else:
                words = sentence.split()
                current: List[str] = []
                for word in words:
                    current.append(word)
                    if len(current) >= max_tokens:
                        pieces.append(" ".join(current))
                        current = []
                if current:
                    pieces.append(" ".join(current))
    return pieces


# ---------------------------------------------------------------------------
# Retrieval: keyword overlap (phase 1)
# ---------------------------------------------------------------------------

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "is", "are", "was",
    "were", "what", "why", "how", "this", "that", "these", "those", "with",
    "for", "on", "at", "as", "by", "be", "it", "its", "you", "your", "can",
    "could", "do", "does", "did", "i", "me", "my", "we", "our", "from",
    "about", "into", "not", "but", "if", "then", "than", "so", "such",
}

_WORD_RE = re.compile(r"[a-z0-9]+")


def _keywords(text: str) -> List[str]:
    return [
        word
        for word in _WORD_RE.findall(text.lower())
        if len(word) >= 3 and word not in _STOPWORDS
    ]


# ---------------------------------------------------------------------------
# SourceIndex
# ---------------------------------------------------------------------------


class SourceIndex:
    """Indexes course folders into the SQLite cache and retrieves the most
    relevant excerpts per question."""

    def __init__(self, cache: SourceCache, max_chunk_tokens: int = 1000):
        self.cache = cache
        self.max_chunk_tokens = max_chunk_tokens

    # -- indexing -----------------------------------------------------------

    def index_folder(self, folder: str) -> Dict[str, int]:
        """Index every supported file in ``folder`` (non-recursive).
        Returns counts: {"indexed": n, "cached": n, "skipped": n}."""
        paths = []
        if os.path.isdir(folder):
            for name in sorted(os.listdir(folder)):
                path = os.path.join(folder, name)
                if os.path.isfile(path):
                    paths.append(path)
        return self.index_paths(paths)

    def index_paths(self, paths: Sequence[str]) -> Dict[str, int]:
        """Index explicit files and/or folders. Files already cached under
        their current content hash are not re-extracted."""
        counts = {"indexed": 0, "cached": 0, "skipped": 0}
        for path in paths:
            if os.path.isdir(path):
                sub = self.index_folder(path)
                for key in counts:
                    counts[key] += sub[key]
                continue
            if not os.path.isfile(path):
                counts["skipped"] += 1
                continue
            extractor = extractor_for(path)
            if extractor is None:
                counts["skipped"] += 1
                continue
            file_hash = sha256_file(path)
            # The current content hash is the cache key: if an entry exists
            # for this exact hash, the file is unchanged and already indexed
            # (a changed file produces a different hash and is re-indexed).
            if self.cache.get(file_hash):
                counts["cached"] += 1
                continue
            try:
                sections = extractor.extract_sections(path)
            except ExtractorUnavailable:
                counts["skipped"] += 1
                continue
            except Exception:
                # Unreadable/corrupt file: skip rather than break reviewing.
                counts["skipped"] += 1
                continue
            if not any(text.strip() for _, text in sections):
                # Image-only file (scanned PDF, photo slides): skipped in v1.
                counts["skipped"] += 1
                continue
            chunks = chunk_sections(
                sections,
                file_name=os.path.basename(path),
                max_tokens=self.max_chunk_tokens,
            )
            self.cache.put(file_hash, path, chunks)
            counts["indexed"] += 1
        return counts

    # -- retrieval ----------------------------------------------------------

    def search(
        self,
        question: str,
        files: Optional[Sequence[str]] = None,
        max_tokens: int = 6000,
        folder: Optional[str] = None,
        paths: Optional[Sequence[str]] = None,
    ) -> List[SourceExcerpt]:
        """Score cached chunks by keyword overlap with ``question`` and
        return the top excerpts within the ``max_tokens`` budget.

        ``paths`` restricts the search to exact source files and/or
        directories (the resolved card sources): a chunk matches when its
        file is one of the paths or lies directly inside one of the
        directories. It wins over ``folder``; ``files`` (legacy basename
        narrowing) wins over both. ``folder`` restricts to one directory.
        With no restriction, all indexed files are searched. Excerpts carry
        their citation label (file name + section) and score.
        """
        keywords = set(_keywords(question))
        if not keywords:
            return []

        restrict = None
        if files:
            restrict = {os.path.basename(f) for f in files} | set(files)
        allowed_files = set()
        allowed_dirs = set()
        for p in paths or []:
            norm = os.path.normpath(os.path.abspath(p))
            if os.path.isdir(norm):
                allowed_dirs.add(norm)
            else:
                allowed_files.add(norm)
        if folder:
            allowed_dirs.add(os.path.normpath(os.path.abspath(folder)))

        scored: List[SourceExcerpt] = []
        for chunk in self.cache.all_chunks():
            if restrict is not None:
                if chunk.file_name not in restrict:
                    continue
            elif allowed_files or allowed_dirs:
                chunk_path = os.path.normpath(os.path.abspath(chunk.path))
                if (
                    chunk_path not in allowed_files
                    and os.path.dirname(chunk_path) not in allowed_dirs
                ):
                    continue
            chunk_words = _WORD_RE.findall(chunk.text.lower())
            if not chunk_words:
                continue
            counts: Dict[str, int] = {}
            for word in chunk_words:
                if word in keywords:
                    counts[word] = counts.get(word, 0) + 1
            if not counts:
                continue
            # Keyword overlap: distinct matched terms dominate, repeated
            # occurrences break ties; normalized by chunk length so long
            # chunks do not win purely by size.
            distinct = len(counts)
            total = sum(counts.values())
            score = (distinct + 0.1 * total) / (1.0 + len(chunk_words) / 500.0)
            scored.append(
                SourceExcerpt(
                    file_name=chunk.file_name,
                    section=chunk.section,
                    text=chunk.text,
                    path=chunk.path,
                    score=score,
                )
            )

        scored.sort(key=lambda excerpt: excerpt.score, reverse=True)

        budgeted: List[SourceExcerpt] = []
        used = 0
        for excerpt in scored:
            cost = estimate_tokens(excerpt.text)
            if used + cost > max_tokens and budgeted:
                continue
            if used + cost > max_tokens and not budgeted:
                # Always return at least the best excerpt, truncated to budget.
                excerpt.text = _truncate_to_budget(excerpt.text, max_tokens)
                budgeted.append(excerpt)
                break
            budgeted.append(excerpt)
            used += cost
            if used >= max_tokens:
                break
        return budgeted


def _truncate_to_budget(text: str, max_tokens: int) -> str:
    words = text.split()
    if len(words) <= max_tokens:
        return text
    # Ellipsis attached to the last word so the word count stays within budget.
    return " ".join(words[:max_tokens]) + "…"
