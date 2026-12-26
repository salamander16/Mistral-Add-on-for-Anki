"""Tests for sources.py: extractors, chunking, indexing, retrieval."""

import os
import zipfile

import pytest

from mistral_tutor import sources
from mistral_tutor.sources import (
    DocxExtractor,
    ExtractorUnavailable,
    FileExtractor,
    PdfExtractor,
    PlainTextExtractor,
    PptxExtractor,
    SourceIndex,
    chunk_sections,
    estimate_tokens,
    extractor_for,
)
from mistral_tutor.storage import CachedChunk, SourceCache, sha256_file


# ---------------------------------------------------------------------------
# Token estimation and extractor registry
# ---------------------------------------------------------------------------


def test_estimate_tokens_counts_words():
    assert estimate_tokens("") == 0
    assert estimate_tokens("one two three") == 3
    assert estimate_tokens("one\ntwo\n\nthree") == 3


def test_extractor_registry_maps_extensions():
    assert isinstance(extractor_for("a.md"), PlainTextExtractor)
    assert isinstance(extractor_for("a.txt"), PlainTextExtractor)
    assert isinstance(extractor_for("a.pdf"), PdfExtractor)
    assert isinstance(extractor_for("a.pptx"), PptxExtractor)
    assert isinstance(extractor_for("a.docx"), DocxExtractor)
    assert extractor_for("a.xyz") is None
    assert extractor_for("no-extension") is None


def test_extractor_hierarchy():
    for cls in (PdfExtractor, PptxExtractor, DocxExtractor, PlainTextExtractor):
        assert issubclass(cls, FileExtractor)


# ---------------------------------------------------------------------------
# PlainTextExtractor
# ---------------------------------------------------------------------------


def test_plain_text_extractor_reads_txt(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("hello\nworld", encoding="utf-8")
    extractor = PlainTextExtractor()
    assert extractor.extract_text(str(path)) == "hello\nworld"
    assert extractor.extract_sections(str(path)) == [("main", "hello\nworld")]


def test_plain_text_extractor_splits_markdown_by_headings(tmp_path):
    path = tmp_path / "course.md"
    path.write_text(
        "intro text\n\n# Chapter 1\nfirst body\n\n## Section 1.1\nsecond body\n",
        encoding="utf-8",
    )
    sections = PlainTextExtractor().extract_sections(str(path))
    assert sections == [
        ("main", "intro text"),
        ("Chapter 1", "first body"),
        ("Section 1.1", "second body"),
    ]


def test_plain_text_extractor_empty_file_yields_no_sections(tmp_path):
    path = tmp_path / "empty.md"
    path.write_text("   \n\n  ", encoding="utf-8")
    assert PlainTextExtractor().extract_sections(str(path)) == []


# ---------------------------------------------------------------------------
# Office extractors (stdlib OOXML: test files are built as real zips, so the
# suite needs no python-docx/python-pptx either)
# ---------------------------------------------------------------------------

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def make_docx(path, paragraphs, styles=None):
    """Build a minimal .docx: paragraphs are (style_id, text) pairs; styles
    maps style_id -> display name (word/styles.xml)."""
    document = (
        f'<w:document xmlns:w="{W_NS}"><w:body>'
        + "".join(
            "<w:p>"
            + (f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else "")
            + f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'
            for style, text in paragraphs
        )
        + "</w:body></w:document>"
    )
    styles_xml = (
        f'<w:styles xmlns:w="{W_NS}">'
        + "".join(
            f'<w:style w:styleId="{sid}"><w:name w:val="{name}"/></w:style>'
            for sid, name in (styles or {}).items()
        )
        + "</w:styles>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr("word/styles.xml", styles_xml)


def make_pptx(path, slides, order=None):
    """Build a minimal .pptx: slides are lists of shape texts; order gives
    the presentation order as 1-based slide numbers (default: sequential)."""
    count = len(slides)
    order = order or list(range(1, count + 1))
    with zipfile.ZipFile(path, "w") as archive:
        for index, shape_texts in enumerate(slides, start=1):
            shapes = "".join(
                "<p:sp><p:txBody>"
                + "".join(
                    f'<a:p><a:r><a:t xml:space="preserve">{line}</a:t></a:r></a:p>'
                    for line in text.split("\n")
                )
                + "</p:txBody></p:sp>"
                for text in shape_texts
            )
            archive.writestr(
                f"ppt/slides/slide{index}.xml",
                f'<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree>'
                + shapes
                + "</p:spTree></p:cSld></p:sld>",
            )
        sld_ids = "".join(f'<p:sldId r:id="rId{i}"/>' for i in order)
        archive.writestr(
            "ppt/presentation.xml",
            f'<p:presentation xmlns:p="{P_NS}" xmlns:r="{R_NS}">'
            f"<p:sldIdLst>{sld_ids}</p:sldIdLst></p:presentation>",
        )
        rels = "".join(
            f'<Relationship Id="rId{i}" Target="slides/slide{i}.xml"/>'
            for i in range(1, count + 1)
        )
        archive.writestr(
            "ppt/_rels/presentation.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + rels
            + "</Relationships>",
        )


def test_pptx_extractor_extracts_slide_sections(tmp_path):
    path = tmp_path / "slides.pptx"
    make_pptx(path, [["Backpropagation"], [], ["Second slide", "with two shapes"]])

    extractor = PptxExtractor()
    # Empty slides are skipped but keep their original number.
    assert extractor.extract_sections(str(path)) == [
        ("slide 1", "Backpropagation"),
        ("slide 3", "Second slide\nwith two shapes"),
    ]
    assert extractor.extract_text(str(path)) == "Backpropagation\n\nSecond slide\nwith two shapes"


def test_pptx_extractor_uses_presentation_order_not_filename_order(tmp_path):
    path = tmp_path / "order.pptx"
    make_pptx(path, [["first"], ["second"]], order=[2, 1])

    assert PptxExtractor().extract_sections(str(path)) == [
        ("slide 1", "second"),
        ("slide 2", "first"),
    ]


def test_pdf_extractor_with_fake_pypdf(monkeypatch, tmp_path):
    """Page-loop logic (labels, empty-page skip) with a fake pypdf module."""
    import sys
    import types

    class FakePage:
        def __init__(self, text):
            self._text = text

        def extract_text(self):
            return self._text

    class FakeReader:
        def __init__(self, path):
            self.pages = [FakePage("page one text"), FakePage(""), FakePage("page three")]

    monkeypatch.setitem(sys.modules, "pypdf", types.SimpleNamespace(PdfReader=FakeReader))
    extractor = PdfExtractor()
    path = str(tmp_path / "x.pdf")
    # Empty pages are skipped; labels follow the original page numbers.
    assert extractor.extract_sections(path) == [("p. 1", "page one text"), ("p. 3", "page three")]
    assert extractor.extract_text(path) == "page one text\n\npage three"


def test_docx_extractor_extracts_heading_sections(tmp_path):
    path = tmp_path / "notes.docx"
    make_docx(
        path,
        paragraphs=[
            ("Heading1", "Title text"),
            ("", "body line one"),
            ("", "body line two"),
            ("Heading2", "Next section"),
            ("", "more body"),
        ],
        styles={"Heading1": "heading 1", "Heading2": "heading 2"},
    )
    extractor = DocxExtractor()
    assert extractor.extract_sections(str(path)) == [
        ("Title text", "body line one\nbody line two"),
        ("Next section", "more body"),
    ]
    assert extractor.extract_text(str(path)) == "body line one\nbody line two\n\nmore body"


def test_docx_extractor_localized_style_id_still_matches(tmp_path):
    """Heading detection resolves style names via styles.xml, so localized
    styleIds (e.g. German Word) still count as headings."""
    path = tmp_path / "localized.docx"
    make_docx(
        path,
        paragraphs=[("Ueberschrift1", "Kapitel"), ("", "body text")],
        styles={"Ueberschrift1": "heading 1"},
    )
    assert DocxExtractor().extract_sections(str(path)) == [("Kapitel", "body text")]


def test_split_oversized_sentence_and_empty_piece_paths():
    from mistral_tutor.sources import _split_oversized

    # Oversized multi-sentence paragraph -> split on sentence boundaries.
    sentences = " ".join(f"Sentence number {i} has several words in it." for i in range(30))
    pieces = _split_oversized(sentences, max_tokens=100)
    assert len(pieces) > 1
    assert all(estimate_tokens(p) <= 100 for p in pieces)

    # A leading separator yields an empty first paragraph: skipped.
    assert _split_oversized("\n\nalpha beta", max_tokens=1000) == ["alpha beta"]

    # An over-budget paragraph is hard-split on words with content preserved.
    # (The empty-sentence guard in _split_oversized is unreachable after
    # paragraph.strip() removes trailing whitespace; it stays as defense.)
    text = "word " * 149 + "word. "
    pieces = _split_oversized(text, max_tokens=100)
    assert all(estimate_tokens(p) <= 100 for p in pieces)
    assert sum(estimate_tokens(p) for p in pieces) == 150


# ---------------------------------------------------------------------------
# Missing libraries raise ExtractorUnavailable (pypdf absent)
# ---------------------------------------------------------------------------


def test_pdf_extractor_reports_missing_library(tmp_path):
    import importlib.util

    if importlib.util.find_spec("pypdf") is not None:
        pytest.skip("pypdf is installed; missing-library path not applicable")
    path = tmp_path / "x.pdf"
    path.write_bytes(b"%PDF-1.4 fake")
    with pytest.raises(ExtractorUnavailable):
        PdfExtractor().extract_sections(str(path))


# ---------------------------------------------------------------------------
# Chunking (~1,000-token passages)
# ---------------------------------------------------------------------------


def test_chunk_sections_short_text_stays_one_chunk():
    chunks = chunk_sections([("main", "short text")], "f.md", max_tokens=1000)
    assert len(chunks) == 1
    assert chunks[0].text == "short text"
    assert chunks[0].file_name == "f.md"
    assert chunks[0].section == "main"


def test_chunk_sections_splits_long_text_within_budget_and_preserves_content():
    words = [f"word{i}" for i in range(2500)]
    text = " ".join(words)
    chunks = chunk_sections([("s1", text)], "f.md", max_tokens=1000)

    assert len(chunks) >= 3
    for chunk in chunks:
        assert estimate_tokens(chunk.text) <= 1000
        assert chunk.section == "s1"
    # No content lost or duplicated by splitting/packing.
    total_words = sum(estimate_tokens(chunk.text) for chunk in chunks)
    assert total_words == 2500


def test_chunk_sections_respects_paragraph_and_sentence_boundaries():
    paragraph_a = "alpha beta gamma. " * 100  # ~500 words
    paragraph_b = "delta epsilon zeta. " * 100
    chunks = chunk_sections(
        [("s1", paragraph_a + "\n\n" + paragraph_b)], "f.md", max_tokens=600
    )
    assert all(estimate_tokens(c.text) <= 600 for c in chunks)
    joined = " ".join(c.text for c in chunks)
    assert "alpha" in joined and "delta" in joined


def test_chunk_sections_keeps_section_labels_per_chunk():
    sections = [("Chapter 1", "a" * 50), ("Chapter 2", "b" * 50)]
    chunks = chunk_sections(sections, "f.md", max_tokens=1000)
    assert {c.section for c in chunks} == {"Chapter 1", "Chapter 2"}


# ---------------------------------------------------------------------------
# SourceIndex indexing
# ---------------------------------------------------------------------------


def make_index(db_path):
    return SourceIndex(SourceCache(db_path))


def test_index_folder_indexes_supported_files_and_skips_others(db_path, tmp_path):
    folder = tmp_path / "course"
    folder.mkdir()
    (folder / "a.md").write_text("# Alpha\ngradient descent material", encoding="utf-8")
    (folder / "b.txt").write_text("plain text notes", encoding="utf-8")
    (folder / "c.xyz").write_text("unsupported", encoding="utf-8")
    (folder / "d.pdf").write_bytes(b"%PDF-1.4 not a real pdf")

    index = make_index(db_path)
    counts = index.index_folder(str(folder))

    # a.md and b.txt indexed; c.xyz unsupported; d.pdf skipped (pypdf missing
    # or unreadable file - either way skipped, never fatal).
    assert counts["indexed"] == 2
    assert counts["skipped"] == 2
    assert counts["cached"] == 0


def test_index_folder_uses_cache_on_second_run(db_path, tmp_path):
    folder = tmp_path / "course"
    folder.mkdir()
    target = folder / "a.md"
    target.write_text("gradient descent material", encoding="utf-8")

    index = make_index(db_path)
    first = index.index_folder(str(folder))
    assert first["indexed"] == 1

    second = index.index_folder(str(folder))
    assert second["indexed"] == 0
    assert second["cached"] == 1


def test_index_detects_changed_files_via_content_hash(db_path, tmp_path):
    folder = tmp_path / "course"
    folder.mkdir()
    target = folder / "a.md"
    target.write_text("version one text", encoding="utf-8")

    index = make_index(db_path)
    index.index_folder(str(folder))

    target.write_text("version two text changed", encoding="utf-8")
    counts = index.index_folder(str(folder))
    assert counts["indexed"] == 1  # re-indexed because the hash changed
    assert counts["cached"] == 0


def test_index_skips_image_only_files(db_path, tmp_path, monkeypatch):
    """Files whose extractor yields no text (scanned PDFs, photo slides)
    are skipped in v1."""

    class ImageOnlyExtractor(FileExtractor):
        extensions = (".fakeimg",)

        def extract_text(self, path):
            return ""

        def extract_sections(self, path):
            return [("main", "")]

    monkeypatch.setitem(sources.EXTRACTOR_REGISTRY, ".fakeimg", ImageOnlyExtractor)
    folder = tmp_path / "course"
    folder.mkdir()
    (folder / "scan.fakeimg").write_bytes(b"\x89PNG fake image bytes")

    index = make_index(db_path)
    counts = index.index_folder(str(folder))
    assert counts["indexed"] == 0
    assert counts["skipped"] == 1


def test_index_paths_accepts_files_and_folders(db_path, tmp_path):
    folder = tmp_path / "course"
    folder.mkdir()
    (folder / "in_folder.md").write_text("folder file text", encoding="utf-8")
    loose = tmp_path / "loose.md"
    loose.write_text("loose file text", encoding="utf-8")

    index = make_index(db_path)
    counts = index.index_paths([str(folder), str(loose), str(tmp_path / "missing.md")])
    assert counts["indexed"] == 2
    assert counts["skipped"] == 1  # missing file


# ---------------------------------------------------------------------------
# Retrieval: keyword overlap with token budget
# ---------------------------------------------------------------------------


def seed_cache(db_path, tmp_path):
    """Two files with distinct vocabulary, indexed into the cache."""
    folder = tmp_path / "course"
    folder.mkdir()
    (folder / "alpha.md").write_text(
        "# Gradients\nthe gradient vanishes during backpropagation through layers",
        encoding="utf-8",
    )
    (folder / "beta.md").write_text(
        "# Cooking\nthe recipe uses flour and sugar for baking bread",
        encoding="utf-8",
    )
    index = make_index(db_path)
    index.index_folder(str(folder))
    return index


def test_search_returns_relevant_excerpt_with_citation_label(db_path, tmp_path):
    index = seed_cache(db_path, tmp_path)
    excerpts = index.search("why does the gradient vanish in backpropagation")

    assert excerpts, "expected at least one excerpt"
    best = excerpts[0]
    assert best.file_name == "alpha.md"
    assert best.section == "Gradients"
    assert best.score > 0
    assert "gradient" in best.text


def test_search_ignores_stopwords_only_questions(db_path, tmp_path):
    index = seed_cache(db_path, tmp_path)
    assert index.search("the a an of to in") == []
    assert index.search("") == []


def test_search_respects_file_restriction(db_path, tmp_path):
    index = seed_cache(db_path, tmp_path)

    restricted = index.search("gradient flour", files=["alpha.md"])
    assert restricted
    assert {e.file_name for e in restricted} == {"alpha.md"}

    unrestricted = index.search("gradient flour")
    assert {e.file_name for e in unrestricted} == {"alpha.md", "beta.md"}


def test_search_scopes_to_folder(db_path, tmp_path):
    """Folder scoping keeps one deck from retrieving another deck's files."""
    cache = SourceCache(db_path)
    folder_a = tmp_path / "a"
    folder_a.mkdir()
    folder_b = tmp_path / "b"
    folder_b.mkdir()
    file_a = folder_a / "alpha.md"
    file_a.write_text("seed alpha", encoding="utf-8")
    file_b = folder_b / "beta.md"
    file_b.write_text("seed beta", encoding="utf-8")
    cache.put(
        sha256_file(str(file_a)),
        str(file_a),
        [CachedChunk("alpha.md", "s1", "gradient descent material")],
    )
    cache.put(
        sha256_file(str(file_b)),
        str(file_b),
        [CachedChunk("beta.md", "s1", "gradient cooking material")],
    )
    index = SourceIndex(cache)

    scoped = index.search("gradient", folder=str(folder_a))
    assert [e.file_name for e in scoped] == ["alpha.md"]
    assert scoped[0].path == os.path.abspath(str(file_a))

    # Per-note files still narrow the search and win over the folder.
    narrowed = index.search("gradient", files=["beta.md"], folder=str(folder_a))
    assert [e.file_name for e in narrowed] == ["beta.md"]


def test_search_scopes_to_paths_files_and_dirs(db_path, tmp_path):
    """The paths restriction accepts both exact files and directories."""
    cache = SourceCache(db_path)
    folder_a = tmp_path / "a"
    folder_a.mkdir()
    folder_b = tmp_path / "b"
    folder_b.mkdir()
    file_a = folder_a / "alpha.md"
    file_a.write_text("seed alpha", encoding="utf-8")
    file_b = folder_b / "beta.md"
    file_b.write_text("seed beta", encoding="utf-8")
    loose = tmp_path / "loose.md"
    loose.write_text("seed loose", encoding="utf-8")
    for path, name in ((file_a, "alpha.md"), (file_b, "beta.md"), (loose, "loose.md")):
        cache.put(
            sha256_file(str(path)),
            str(path),
            [CachedChunk(name, "s1", "gradient material")],
        )
    index = SourceIndex(cache)

    # Directory entry: everything directly inside it.
    assert [e.file_name for e in index.search("gradient", paths=[str(folder_a)])] == ["alpha.md"]
    # Exact file entry.
    assert [e.file_name for e in index.search("gradient", paths=[str(file_b)])] == ["beta.md"]
    # Mixed: one directory plus one loose file.
    assert {e.file_name for e in index.search("gradient", paths=[str(folder_a), str(loose)])} == {
        "alpha.md",
        "loose.md",
    }


def test_search_respects_token_budget(db_path, tmp_path):
    cache = SourceCache(db_path)
    source = tmp_path / "big.md"
    source.write_text("seed", encoding="utf-8")
    chunks = [
        CachedChunk("big.md", f"s{i}", "keyword " + "filler " * 50) for i in range(10)
    ]
    cache.put(sha256_file(str(source)), str(source), chunks)
    index = SourceIndex(cache)

    excerpts = index.search("keyword", max_tokens=120)
    assert excerpts
    total = sum(estimate_tokens(e.text) for e in excerpts)
    assert total <= 120


def test_search_scores_more_specific_chunk_higher(db_path, tmp_path):
    cache = SourceCache(db_path)
    source = tmp_path / "rank.md"
    source.write_text("seed", encoding="utf-8")
    chunks = [
        CachedChunk("rank.md", "weak", "gradient mention once " + "filler " * 100),
        CachedChunk("rank.md", "strong", "gradient gradient gradient vanishing gradient"),
    ]
    cache.put(sha256_file(str(source)), str(source), chunks)
    index = SourceIndex(cache)

    excerpts = index.search("gradient vanishing", max_tokens=6000)
    assert excerpts[0].section == "strong"


# ---------------------------------------------------------------------------
# Coverage additions: extractor defaults, index error paths, search edges
# ---------------------------------------------------------------------------


def test_file_extractor_default_sections(tmp_path):
    class MinimalExtractor(FileExtractor):
        extensions = (".min",)

        def extract_text(self, path):
            return "hello world"

    path = tmp_path / "a.min"
    path.write_text("x", encoding="utf-8")
    assert MinimalExtractor().extract_sections(str(path)) == [("main", "hello world")]

    class EmptyExtractor(MinimalExtractor):
        def extract_text(self, path):
            return "   "

    assert EmptyExtractor().extract_sections(str(path)) == []


def test_index_skips_corrupt_docx(db_path, tmp_path):
    """A .docx that is not a valid OOXML zip is skipped, never fatal."""
    folder = tmp_path / "course"
    folder.mkdir()
    (folder / "bad.docx").write_bytes(b"PK not a real zip")
    counts = make_index(db_path).index_folder(str(folder))
    assert counts["indexed"] == 0
    assert counts["skipped"] == 1


def test_index_skips_corrupt_files(db_path, tmp_path, monkeypatch):
    class CorruptExtractor(FileExtractor):
        extensions = (".corrupt",)

        def extract_text(self, path):
            return ""

        def extract_sections(self, path):
            raise ValueError("corrupt file")

    monkeypatch.setitem(sources.EXTRACTOR_REGISTRY, ".corrupt", CorruptExtractor)
    folder = tmp_path / "course"
    folder.mkdir()
    (folder / "bad.corrupt").write_bytes(b"garbage")

    counts = make_index(db_path).index_folder(str(folder))
    assert counts["indexed"] == 0
    assert counts["skipped"] == 1


def test_index_skips_when_extractor_unavailable(db_path, tmp_path, monkeypatch):
    class UnavailableExtractor(FileExtractor):
        extensions = (".unavail",)

        def extract_text(self, path):
            return ""

        def extract_sections(self, path):
            raise ExtractorUnavailable("library missing")

    monkeypatch.setitem(sources.EXTRACTOR_REGISTRY, ".unavail", UnavailableExtractor)
    folder = tmp_path / "course"
    folder.mkdir()
    (folder / "a.unavail").write_bytes(b"data")

    counts = make_index(db_path).index_folder(str(folder))
    assert counts["indexed"] == 0
    assert counts["skipped"] == 1


def test_search_skips_chunks_without_words(db_path, tmp_path):
    cache = SourceCache(db_path)
    source = tmp_path / "p.md"
    source.write_text("seed", encoding="utf-8")
    cache.put(
        sha256_file(str(source)),
        str(source),
        [
            CachedChunk("p.md", "s1", "!!! ??? ..."),
            CachedChunk("p.md", "s2", "gradient descent"),
        ],
    )
    excerpts = SourceIndex(cache).search("gradient")
    assert [e.section for e in excerpts] == ["s2"]


def test_truncate_to_budget_direct():
    from mistral_tutor.sources import _truncate_to_budget

    assert _truncate_to_budget("one two", 5) == "one two"  # within budget: unchanged
    assert _truncate_to_budget("one two three", 2) == "one two…"


def test_search_breaks_when_budget_exactly_reached(db_path, tmp_path):
    cache = SourceCache(db_path)
    source = tmp_path / "b.md"
    source.write_text("seed", encoding="utf-8")
    chunks = [CachedChunk("b.md", f"s{i}", "keyword " + "filler " * 49) for i in range(3)]
    cache.put(sha256_file(str(source)), str(source), chunks)

    # Each chunk is 50 words; two exactly fill the 100-word budget, so the
    # third is never considered.
    excerpts = SourceIndex(cache).search("keyword", max_tokens=100)
    assert len(excerpts) == 2
    assert sum(estimate_tokens(e.text) for e in excerpts) == 100


# ---------------------------------------------------------------------------
# Coverage additions: OOXML edge cases (missing zip parts / XML elements)
# ---------------------------------------------------------------------------


def test_pptx_missing_presentation_parts_falls_back_to_numeric_order(tmp_path):
    """sources.py:171-172 — a .pptx whose zip lacks ppt/presentation.xml or
    its .rels falls back to numeric slide-filename order."""
    for name, extra_parts in (
        ("no_pres.pptx", {}),
        (
            "no_rels.pptx",
            {"ppt/presentation.xml": f'<p:presentation xmlns:p="{P_NS}"/>'},
        ),
    ):
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as archive:
            for n in (1, 2, 10):
                archive.writestr(
                    f"ppt/slides/slide{n}.xml",
                    f'<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree>'
                    f'<p:sp><p:txBody><a:p><a:r><a:t>slide {n}</a:t></a:r></a:p>'
                    "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
                )
            for part, xml in extra_parts.items():
                archive.writestr(part, xml)

        # Numeric order (1, 2, 10), not lexicographic (1, 10, 2); section
        # labels follow the enumeration index, not the filename number.
        assert PptxExtractor().extract_sections(str(path)) == [
            ("slide 1", "slide 1"),
            ("slide 2", "slide 2"),
            ("slide 3", "slide 10"),
        ]


def test_pptx_slide_without_sp_tree_yields_no_text(tmp_path):
    """sources.py:195 — a slide XML with no cSld/spTree yields '' and the
    slide is skipped."""
    path = tmp_path / "bare.pptx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "ppt/slides/slide1.xml",
            f'<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld/></p:sld>',
        )

    extractor = PptxExtractor()
    assert extractor.extract_sections(str(path)) == []
    assert extractor.extract_text(str(path)) == ""


def test_pptx_shape_without_tx_body_is_skipped(tmp_path):
    """sources.py:200 — a shape with no txBody is skipped while shapes with
    one still contribute their text."""
    path = tmp_path / "mixed.pptx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "ppt/slides/slide1.xml",
            f'<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree>'
            "<p:sp><p:nvSpPr/></p:sp>"
            "<p:sp><p:txBody><a:p><a:r><a:t>kept text</a:t></a:r></a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:sld>",
        )

    assert PptxExtractor().extract_sections(str(path)) == [("slide 1", "kept text")]


def test_docx_without_styles_xml_falls_back_to_raw_style_ids(tmp_path):
    """sources.py:239-240 — a .docx whose zip lacks word/styles.xml gets an
    empty style-name map, so heading detection falls back to raw styleIds."""
    path = tmp_path / "no_styles.docx"
    document = (
        f'<w:document xmlns:w="{W_NS}"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>'
        "<w:r><w:t>Title</w:t></w:r></w:p>"
        '<w:p><w:r><w:t>body text</w:t></w:r></w:p>'
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document)
        # Deliberately no word/styles.xml part.

    # heading_names == {} -> the raw styleId "Heading1" is used as the style
    # name and still matches the heading check (case-insensitive).
    assert DocxExtractor().extract_sections(str(path)) == [("Title", "body text")]


def test_docx_document_without_body_yields_no_paragraphs(tmp_path):
    """sources.py:257 — word/document.xml with no w:body element yields no
    paragraphs and therefore no sections."""
    path = tmp_path / "no_body.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{W_NS}"><w:background/></w:document>',
        )
        archive.writestr("word/styles.xml", f'<w:styles xmlns:w="{W_NS}"/>')

    extractor = DocxExtractor()
    assert extractor.extract_sections(str(path)) == []
    assert extractor.extract_text(str(path)) == ""


def test_split_oversized_skips_empty_sentence_pieces(monkeypatch):
    """sources.py:372-373 — the `if not sentence: continue` guard.

    With the shipped splitter this guard is defensive: every paragraph is
    .strip()ed before the sentence split runs, and the splitter pattern
    (sentence punctuation followed by one-or-more whitespace) can match
    neither at position 0 (lookbehind), nor at the end of a stripped string
    (no trailing whitespace survives strip, and re's whitespace class agrees
    with str.isspace() on every codepoint), nor twice adjacently — so no
    input text yields an empty piece. The module-level splitter is therefore
    patched with the zero-width-capable variant re.compile(r"(?<=[.!?])\\s*"),
    under which a paragraph ending at a sentence boundary DOES split off a
    trailing empty piece — exactly what the guard protects against.
    """
    import re

    from mistral_tutor.sources import _split_oversized

    monkeypatch.setattr(sources, "_SENTENCE_SPLIT_RE", re.compile(r"(?<=[.!?])\s*"))

    # "one. two." (2 tokens > budget 1) splits into ["one.", "two.", ""]:
    # the trailing empty piece must be skipped, not emitted as a chunk.
    assert _split_oversized("one. two.", max_tokens=1) == ["one.", "two."]
