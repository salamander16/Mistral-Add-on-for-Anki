"""Tests for context.py: HTML stripping, ContextBlock rendering, and the
ContextBuilder rules (cloze safety, back-only-after-reveal)."""

from mistral_tutor.context import (
    ContextBlock,
    ContextBuilder,
    Side,
    strip_html,
)
from mistral_tutor.sources import SourceExcerpt, SourceIndex
from mistral_tutor.storage import SourceCache

from fakes import FakeCard, FakeNote


# ---------------------------------------------------------------------------
# HTML stripping (stdlib fallback; Anki uses stripHTMLMedia)
# ---------------------------------------------------------------------------


def test_strip_html_removes_tags_and_media():
    html = '<b>Bold</b> text<br>line2<img src="x.png"> <script>var x=1;</script>'
    stripped = strip_html(html)
    assert "Bold" in stripped
    assert "line2" in stripped
    assert "<b>" not in stripped
    assert "<img" not in stripped
    assert "var x" not in stripped


def test_strip_html_unescapes_entities():
    assert strip_html("a &amp; b &lt;tag&gt;") == "a & b <tag>"


def test_strip_html_empty_input():
    assert strip_html("") == ""


# ---------------------------------------------------------------------------
# Anki stripper loading (strip_html_media preferred; stripHTMLMedia deprecated)
# ---------------------------------------------------------------------------


def test_load_anki_strip_prefers_new_name():
    from types import SimpleNamespace

    from mistral_tutor.context import _load_anki_strip_html_media

    fake_utils = SimpleNamespace(
        strip_html_media=lambda h: "NEW:" + h,
        stripHTMLMedia=lambda h: "OLD:" + h,
    )
    fn = _load_anki_strip_html_media(import_module=lambda name: fake_utils)
    assert fn("x") == "NEW:x"


def test_load_anki_strip_falls_back_to_deprecated_name():
    from types import SimpleNamespace

    from mistral_tutor.context import _load_anki_strip_html_media

    fake_utils = SimpleNamespace(stripHTMLMedia=lambda h: "OLD:" + h)
    fn = _load_anki_strip_html_media(import_module=lambda name: fake_utils)
    assert fn("x") == "OLD:x"


def test_load_anki_strip_none_when_anki_missing():
    from mistral_tutor.context import _load_anki_strip_html_media

    def raising_importer(name):
        raise ImportError(name)

    assert _load_anki_strip_html_media(import_module=raising_importer) is None


def test_load_anki_strip_none_when_neither_name_exists():
    from types import SimpleNamespace

    from mistral_tutor.context import _load_anki_strip_html_media

    assert _load_anki_strip_html_media(import_module=lambda name: SimpleNamespace()) is None


# ---------------------------------------------------------------------------
# ContextBlock rendering
# ---------------------------------------------------------------------------


def make_block(**overrides):
    fields = dict(
        side=Side.QUESTION,
        card_front="What is backpropagation?",
        card_back=None,
        deck_path="Biology::Week 3",
        tags=["backpropagation", "gradients"],
        note_type="Basic",
        is_cloze=False,
        source_files=["lecture03.pdf"],
        source_excerpts=[
            SourceExcerpt("lecture03.pdf", "3.2", "chain rule text", score=1.0)
        ],
    )
    fields.update(overrides)
    return ContextBlock(**fields)


def test_render_question_side_hides_card_back():
    # Even if a back text was passed, the question side must not render it.
    block = make_block(card_back="the answer is X")
    rendered = block.render()
    assert "SIDE: question" in rendered
    assert "CARD FRONT:" in rendered
    assert "What is backpropagation?" in rendered
    assert "CARD BACK:" not in rendered
    assert "the answer is X" not in rendered


def test_render_answer_side_includes_card_back():
    block = make_block(side=Side.ANSWER, card_back="the answer is X")
    rendered = block.render()
    assert "SIDE: answer" in rendered
    assert "CARD BACK:" in rendered
    assert "the answer is X" in rendered


def test_render_contains_deck_tags_note_type_and_sources():
    rendered = make_block().render()
    assert "DECK: Biology::Week 3" in rendered
    assert "TAGS: backpropagation, gradients" in rendered
    assert "NOTE TYPE: Basic" in rendered
    assert "- lecture03.pdf" in rendered
    assert "[lecture03.pdf, 3.2]" in rendered
    assert "chain rule text" in rendered


def test_render_marks_cloze_note_type():
    rendered = make_block(note_type="Cloze", is_cloze=True).render()
    assert "NOTE TYPE: Cloze (cloze deletion" in rendered


def test_render_empty_sources_and_excerpts():
    rendered = make_block(source_files=[], source_excerpts=[], tags=[]).render()
    assert "TAGS: none" in rendered
    assert "SOURCE FILES:\nnone" in rendered
    assert "SOURCE EXCERPTS:\nnone" in rendered


# ---------------------------------------------------------------------------
# ContextBuilder
# ---------------------------------------------------------------------------


def make_builder(make_config, db_path, deck_sources=None, max_source_tokens=6000):
    config = make_config(
        values={
            "deck_sources": deck_sources or {},
            "max_source_tokens": max_source_tokens,
        }
    )
    index = SourceIndex(SourceCache(db_path))
    builder = ContextBuilder(config, index, deck_name_resolver=lambda card: "ML::Week 3")
    return builder, config, index


def test_builder_uses_rendered_sides_not_raw_fields(make_config, db_path):
    """Cloze safety: the builder must use card.question() /
    card.answer(), never raw note fields."""
    builder, _, _ = make_builder(make_config, db_path)
    note = FakeNote(fields={"Front": "RAW {{c1::Paris}} FIELD", "Back": "RAW BACK"})
    card = FakeCard(
        question="The capital of France is [...]",  # Anki-rendered cloze
        answer="The capital of France is Paris",
        note=note,
    )

    block = builder.build_context_block(card, Side.QUESTION)
    assert block.card_front == "The capital of France is [...]"
    assert "Paris" not in block.card_front
    assert "RAW" not in block.card_front


def test_builder_hides_back_until_revealed(make_config, db_path):
    builder, _, _ = make_builder(make_config, db_path)
    note = FakeNote()
    card = FakeCard(question="Q?", answer="A!", note=note)

    question_block = builder.build_context_block(card, Side.QUESTION)
    assert question_block.card_back is None

    answer_block = builder.build_context_block(card, Side.ANSWER)
    assert answer_block.card_back == "A!"


def test_builder_strips_html_from_rendered_sides(make_config, db_path):
    builder, _, _ = make_builder(make_config, db_path)
    card = FakeCard(
        question="<b>Question</b> with <img src='x'> media",
        answer="<i>Answer</i>",
        note=FakeNote(),
    )
    block = builder.build_context_block(card, Side.ANSWER)
    assert block.card_front == "Question with media"
    assert block.card_back == "Answer"


def test_builder_collects_tags_deck_note_type_and_cloze_flag(make_config, db_path):
    builder, _, _ = make_builder(make_config, db_path)
    note = FakeNote(
        tags=["exam-2027", "gradients"],
        note_type={"name": "Cloze", "type": 1},
    )
    card = FakeCard(question="Q [...]", answer="A", note=note)

    block = builder.build_context_block(card, Side.QUESTION)
    assert block.tags == ["exam-2027", "gradients"]
    assert block.deck_path == "ML::Week 3"
    assert block.note_type == "Cloze"
    assert block.is_cloze is True


def test_resolve_source_files_card_level_entries_win(make_config, db_path, tmp_path):
    folder = tmp_path / "ml"
    folder.mkdir()
    (folder / "a.md").write_text("alpha", encoding="utf-8")
    (folder / "b.md").write_text("beta", encoding="utf-8")

    builder, _, _ = make_builder(
        make_config, db_path, deck_sources={"ML": str(folder)}
    )
    note = FakeNote(fields={"Sources": "a.md, b.md, missing.md"})

    resolved = builder.resolve_source_files(note, "ML::Week 3")
    # Card level wins: only the note's own files, not the deck folder.
    # Missing files are skipped.
    assert resolved == [str(folder / "a.md"), str(folder / "b.md")]


def test_resolve_source_files_without_note_field_returns_folder_only(make_config, db_path, tmp_path):
    folder = tmp_path / "ml"
    folder.mkdir()
    builder, _, _ = make_builder(make_config, db_path, deck_sources={"ML": str(folder)})

    assert builder.resolve_source_files(FakeNote(), "ML::Week 3") == [str(folder)]
    # No deck mapping -> nothing resolved.
    builder2, _, _ = make_builder(make_config, db_path, deck_sources={"Other": str(folder)})
    assert builder2.resolve_source_files(FakeNote(), "ML::Week 3") == []


def test_build_context_block_retrieves_source_excerpts(make_config, db_path, tmp_path):
    folder = tmp_path / "ml"
    folder.mkdir()
    (folder / "w03.md").write_text(
        "# Backprop\nthe chain rule drives backpropagation through the network",
        encoding="utf-8",
    )
    builder, _, _ = make_builder(make_config, db_path, deck_sources={"ML": str(folder)})
    card = FakeCard(question="How does backpropagation work?", answer="...", note=FakeNote())

    block = builder.build_context_block(
        card, Side.QUESTION, question_text="explain backpropagation chain rule"
    )

    assert block.source_excerpts, "expected retrieved excerpts"
    assert block.source_excerpts[0].file_name == "w03.md"
    rendered = block.render()
    assert "[w03.md, Backprop]" in rendered
    assert "chain rule" in rendered


def test_snapshot_defers_source_indexing_until_background_build(make_config, db_path, tmp_path):
    folder = tmp_path / "ml"
    folder.mkdir()
    (folder / "w03.md").write_text(
        "# Backprop\nthe chain rule drives backpropagation through the network",
        encoding="utf-8",
    )
    builder, _, index = make_builder(make_config, db_path, deck_sources={"ML": str(folder)})
    card = FakeCard(question="How does backpropagation work?", answer="...", note=FakeNote())

    snapshot = builder.snapshot_card(card, Side.QUESTION)

    assert index.cache.all_chunks() == []  # no file indexing during GUI snapshot
    assert snapshot.card_front == "How does backpropagation work?"

    block = builder.build_from_snapshot(snapshot, question_text="backpropagation chain rule")

    assert index.cache.all_chunks()  # indexing happens in the background build
    assert block.source_excerpts
    assert block.source_excerpts[0].file_name == "w03.md"


def test_build_context_block_respects_max_source_tokens(make_config, db_path, tmp_path):
    folder = tmp_path / "ml"
    folder.mkdir()
    (folder / "big.md").write_text(
        "keyword " + "filler " * 200, encoding="utf-8"
    )
    builder, _, _ = make_builder(
        make_config, db_path, deck_sources={"ML": str(folder)}, max_source_tokens=50
    )
    card = FakeCard(question="keyword?", answer="...", note=FakeNote())

    block = builder.build_context_block(card, Side.QUESTION, question_text="keyword")
    total = sum(len(e.text.split()) for e in block.source_excerpts)
    assert total <= 50


# ---------------------------------------------------------------------------
# Coverage additions: note-type variants and missing source index
# ---------------------------------------------------------------------------


def test_builder_note_type_object_form(make_config, db_path):
    """Note types exposed as objects (not dicts) are handled too."""

    class ObjNoteType:
        name = "My Cloze Type"
        is_cloze = True

    builder, _, _ = make_builder(make_config, db_path)
    note = FakeNote(note_type=ObjNoteType())
    card = FakeCard(question="Q [...]", answer="A", note=note)

    block = builder.build_context_block(card, Side.QUESTION)
    assert block.note_type == "My Cloze Type"
    assert block.is_cloze is True


def test_builder_tolerates_note_type_errors(make_config, db_path):
    class BadNote(FakeNote):
        def note_type(self):
            raise RuntimeError("boom")

    builder, _, _ = make_builder(make_config, db_path)
    card = FakeCard(question="Q", answer="A", note=BadNote())

    block = builder.build_context_block(card, Side.QUESTION)
    assert block.note_type == ""
    assert block.is_cloze is False


def test_builder_without_source_index(make_config, db_path):
    config = make_config(values={"deck_sources": {}})
    builder = ContextBuilder(config, None, deck_name_resolver=lambda card: "D")
    card = FakeCard(question="Q", answer="A", note=FakeNote())

    block = builder.build_context_block(card, Side.QUESTION, question_text="q")
    assert block.source_excerpts == []
    assert block.source_files == []


def test_builder_cloze_detected_from_note_type_name(make_config, db_path):
    """A note type whose name says 'cloze' is flagged even when the type
    field does not mark it as cloze."""
    builder, _, _ = make_builder(make_config, db_path)
    note = FakeNote(note_type={"name": "My Cloze Notes", "type": 0})
    block = builder.build_context_block(FakeCard(question="Q", answer="A", note=note), Side.QUESTION)
    assert block.is_cloze is True
    assert block.note_type == "My Cloze Notes"


def test_resolve_source_files_empty_field_name_and_entries(make_config, db_path, tmp_path):
    folder = tmp_path / "ml"
    folder.mkdir()
    (folder / "a.md").write_text("alpha", encoding="utf-8")
    builder, config, _ = make_builder(make_config, db_path, deck_sources={"ML": str(folder)})

    # Empty configured field name -> no per-note lookup, folder only.
    config.note_source_field = ""
    note = FakeNote(fields={"Sources": "a.md"})
    assert builder.resolve_source_files(note, "ML::Week 3") == [str(folder)]

    # Empty entries in the Sources list are skipped; missing files too.
    # Card level wins over the deck folder.
    config.note_source_field = "Sources"
    note = FakeNote(fields={"Sources": "a.md, , ,missing.md"})
    assert builder.resolve_source_files(note, "ML::Week 3") == [str(folder / "a.md")]


def test_build_context_block_scopes_retrieval_to_resolved_folder(make_config, db_path, tmp_path):
    """A card only retrieves excerpts from its own deck's folder, even when
    other decks' files are already in the shared cache."""
    folder_a = tmp_path / "a"
    folder_a.mkdir()
    folder_b = tmp_path / "b"
    folder_b.mkdir()
    (folder_a / "a.md").write_text(
        "# Alpha\ngradient descent material", encoding="utf-8"
    )
    (folder_b / "b.md").write_text(
        "# Beta\ngradient cooking material", encoding="utf-8"
    )
    builder, _, index = make_builder(
        make_config,
        db_path,
        deck_sources={"ML": str(folder_a), "Other": str(folder_b)},
    )
    # The other deck's files are already indexed in the shared cache.
    index.index_folder(str(folder_b))

    card = FakeCard(question="How does gradient descent work?", answer="...", note=FakeNote())
    block = builder.build_context_block(card, Side.QUESTION, question_text="gradient descent")

    assert block.source_excerpts
    assert {e.file_name for e in block.source_excerpts} == {"a.md"}


def test_resolve_source_files_card_directory_entry(make_config, db_path, tmp_path):
    """A card can link a whole directory via its source field."""
    folder = tmp_path / "ml"
    folder.mkdir()
    chapter = folder / "week3"
    chapter.mkdir()
    (chapter / "notes.md").write_text("neuron notes", encoding="utf-8")
    builder, _, _ = make_builder(make_config, db_path, deck_sources={"ML": str(folder)})
    note = FakeNote(fields={"Sources": "week3"})
    assert builder.resolve_source_files(note, "ML::Week 3") == [str(chapter)]


def test_resolve_source_files_absolute_path_without_deck_mapping(make_config, db_path, tmp_path):
    """Absolute card entries work even when no deck is mapped."""
    builder, _, _ = make_builder(make_config, db_path, deck_sources={})
    source = tmp_path / "loose.md"
    source.write_text("loose material", encoding="utf-8")
    note = FakeNote(fields={"Sources": str(source)})
    assert builder.resolve_source_files(note, "Unmapped::Deck") == [str(source)]


def test_resolve_source_files_relative_entry_needs_deck_folder(make_config, db_path, tmp_path):
    builder, _, _ = make_builder(make_config, db_path, deck_sources={})
    note = FakeNote(fields={"Sources": "relative.md"})
    assert builder.resolve_source_files(note, "Unmapped::Deck") == []


def test_build_context_block_retrieves_from_card_linked_directory(make_config, db_path, tmp_path):
    """End-to-end: a card linked to a directory retrieves from that directory."""
    folder = tmp_path / "ml"
    folder.mkdir()
    chapter = folder / "week3"
    chapter.mkdir()
    (chapter / "notes.md").write_text(
        "# Neurons\ngradient signals travel along neurons", encoding="utf-8"
    )
    builder, _, _ = make_builder(make_config, db_path, deck_sources={"ML": str(folder)})
    note = FakeNote(fields={"Sources": "week3"})
    card = FakeCard(question="How do gradient signals travel?", answer="...", note=note)

    block = builder.build_context_block(card, Side.QUESTION, question_text="gradient signals neurons")

    assert block.source_excerpts
    assert {e.file_name for e in block.source_excerpts} == {"notes.md"}


def test_resolve_source_files_tolerates_html_from_generators(make_config, db_path, tmp_path):
    """Generator-written Sources fields may contain <br>-joined HTML citations;
    non-path citation parts (e.g. 'section 1.1') are skipped."""
    folder = tmp_path / "ml"
    folder.mkdir()
    (folder / "a.md").write_text("alpha", encoding="utf-8")
    (folder / "b.md").write_text("beta", encoding="utf-8")
    builder, _, _ = make_builder(make_config, db_path, deck_sources={"ML": str(folder)})
    note = FakeNote(fields={"Sources": "a.md, section 1.1<br>b.md, section 2.2"})
    resolved = builder.resolve_source_files(note, "ML::Week 3")
    assert resolved == [str(folder / "a.md"), str(folder / "b.md")]


# ---------------------------------------------------------------------------
# Coverage addition: strip_html delegating to Anki's stripper (context.py:76)
# ---------------------------------------------------------------------------


def test_strip_html_delegates_to_anki_stripper_when_available(monkeypatch):
    """When the module-level _anki_strip_html_media is set (inside Anki),
    strip_html returns that stripper's output .strip()ed instead of running
    the stdlib regex fallback."""
    import mistral_tutor.context as context_module

    calls = []

    def fake_anki_strip(html_text):
        calls.append(html_text)
        return "  " + html_text.upper() + "  "

    monkeypatch.setattr(context_module, "_anki_strip_html_media", fake_anki_strip)

    # Tags survive (the stdlib fallback would have removed them), the fake
    # was called with the raw input, and its output is stripped of the
    # surrounding whitespace.
    assert strip_html("<b>hello</b>") == "<B>HELLO</B>"
    assert calls == ["<b>hello</b>"]
