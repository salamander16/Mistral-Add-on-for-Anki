# Mistral AI Add-on for Anki

**Design document and system prompt**, version 1.0 (December 2026)
Owner: Sander Schepers

## 1. Summary

A native Anki add-on that adds a docked **Mistral side panel** to the review screen. While reviewing, the panel knows which card is on screen, which deck and tags it belongs to, and which course files are linked to it. It supports free-form questions about the card, a one-click **Explain** button, and grounded answers retrieved from linked source files. All AI calls go to the Mistral Chat Completions API on La Plateforme, using **`mistral-small-latest`** by default (cheapest and fastest option in the current lineup, with image input support if we later upgrade the flow to a vision model).

Decisions already taken:

| Decision | Choice |
| --- | --- |
| Window | Side panel docked inside Anki (API-driven, not Vibe/CLI) |
| Delivery | Design doc + prompt (no code yet) |
| Authentication | API key from the Mistral console, covered by the included API usage of the Vibe Education (student) plan |
| File linking | Deck folder always provided, plus per-note `Sources` field |
| Source formats | PDF (most material), PowerPoint, DOCX, Markdown, plain text |
| Default model | `mistral-small-latest` |
| Chat memory | Conversations stored per card and restored when the card returns |

## 2. Architecture

```mermaid
flowchart TD
  subgraph Anki
    R[Reviewer screen] -->|gui_hooks.reviewer_did_show_question / _answer| Ctx[Context builder]
    R -->|state_did_change| P[Side panel - AnkiWebView]
    P -->|pycmd bridge - user message or Explain| W[Worker - QThread]
    Ctx --> W
    IDX[Source file index - SQLite cache] --> Ctx
    CFG[Add-on config - JSON] --> Ctx
    CFG --> IDX
  end
  W -->|HTTPS POST /v1/chat/completions, stream=true| M[Mistral API - La Plateforme]
  M -->|token stream| W
  W -->|Qt signals| P
```

**Components**

1. **Side panel** (`panel.py`): a `QDockWidget` attached to the Anki main window, containing an `AnkiWebView` with a small HTML/JS chat UI (message list, input box, Explain button, status line). JavaScript reaches Python through the standard `pycmd` bridge; Python pushes streamed tokens into the page with `webview.eval()`.
2. **Context builder** (`context.py`): on every card change, collects the card front, the back (only after it is revealed), the deck path, note tags, the note type, and resolved source files. Strips Anki's HTML with `anki.utils.stripHTMLMedia`.
3. **Source index** (`sources.py`): extracts and caches text from linked course files, and retrieves the most relevant excerpts per question (Section 5).
4. **Worker** (`api.py`): a background thread that calls the Mistral Chat Completions API with `stream=True`, re-assembles the system prompt + context block + chat history, and forwards chunks to the UI via Qt signals so Anki never freezes.

## 3. Requirements walkthrough

### R1. Window with Mistral while evaluating a card

- A dockable panel on the right of the main window, toggled with `Ctrl+Shift+M` (configurable) or the toolbar icon.
- It stays in sync with the reviewer through Anki's official hooks:
  - `gui_hooks.reviewer_did_show_question(card)`: sets `SIDE: question`, clears the previous card's conversation.
  - `gui_hooks.reviewer_did_show_answer(card)`: sets `SIDE: answer`, makes the card back available to the model.
  - `gui_hooks.state_did_change` / `reviewer_will_end`: panel goes idle outside review mode.
- Conversations are **stored per card**, keyed by note ID in the add-on's SQLite database. When a card returns in a later review session, its previous conversation is loaded into the panel (collapsed at the top) and replayed to the model as chat history, so the AI picks up where it left off instead of reasoning from scratch. A **Clear** button restarts the conversation.
- The context block is re-sent with every API call (the Chat Completions API is stateless), so the conversation history is kept in the add-on and replayed per message.

### R2. Ask questions about the card

- Free-text chat in the panel. Each user message triggers a source search (R4), builds the context block, and calls the API with the full session history.
- Responses **stream** into the panel for perceived speed, with a stop button.
- The model sees the card's front always, and the back only after the answer is revealed. The system prompt forbids revealing the answer while `SIDE: question` (Section 7), so asking about a card does not break active recall.

### R3. Explain button

One button, two behaviors depending on the visible side:

- **Question side**: sends the fixed request *"EXPLAIN this card's concept. Do not reveal the answer."* The model explains what the question is about, defines terms, and outlines how to reason toward the answer.
- **Answer side**: sends *"EXPLAIN why this answer is correct, step by step."* The model produces a step-by-step justification (the default preference), optionally pointing out the common mistake the card guards against.

The button is also bound to `Ctrl+Shift+E`. Both canned requests still carry the full context block, so explanations are grounded in the same deck, tags, and sources.

### R4. Link flashcards to files the AI can search

Two layers, matching the decision in Section 1:

1. **Deck folder (always on)**: config maps a deck (or wildcard like `"Secure Software*"`) to a folder of course material. Everything in that folder is searchable for every card in the deck.
2. **Per-note file links (optional, narrowing)**: if a note has text in its `Sources` field (comma-separated file names, resolved against the deck folder), those specific files are prioritized for that card. Useful when one deck covers a whole course but a card belongs to one specific chapter or paper. The `Sources` field is added automatically to all note types on first run and can simply be left empty on notes that do not need it.

**Search flow** (`sources.py`):

- On first use per folder, extract plain text from the course material: PDFs with `pypdf`, PowerPoint decks with `python-pptx`, Word documents with `python-docx`, plus Markdown and plain text. Chunk it into ~1,000-token passages and store them in a SQLite cache keyed by file hash (so re-indexing only happens when files change).
- Per question: score chunks by keyword overlap (cheap, offline, phase 1). Phase 2 option: embed chunks once with Mistral's embeddings endpoint and do semantic retrieval, which handles paraphrased questions like "why is the gradient vanishing here" much better.
- The top excerpts (capped at a configurable budget, default ~6,000 tokens) go into the context block as `SOURCE EXCERPTS`, each labeled with its file name and section. The model must cite these labels and must say when the excerpts do not contain the answer.
- Image-only files (scanned PDFs, photo slides) are skipped in v1: they would need OCR, which is deferred to the last suggestion in Section 8. Text-based PDFs and PPTX files, which make up most of the course material, work out of the box.

### R5. Labels so the AI knows the chapter

The context builder sends, every call:

- `DECK`: full deck path, e.g. `Machine Learning::Week 3 - Neural Networks` (decks and subdecks are the natural chapter structure).
- `TAGS`: the note's tags, e.g. `backpropagation, gradients, exam-2027`.
- `NOTE TYPE`: e.g. `Basic (optional reversed)` or `Cloze`, with a flag when the card is a cloze deletion, so the model understands the `{{c1::...}}` syntax.
- **Cloze safety**: for cloze cards the context builder uses Anki's *rendered* sides (`card.question()` / `card.answer()`), never the raw note field. On the question side Anki itself replaces the deletion with `[...]`, so the hidden answer is never leaked to the model before it is revealed, and rule 1 of the prompt still applies on top.
- `CARD FRONT` / `CARD BACK` (back only when revealed) and `SIDE`.
- `SOURCE FILES`: deck folder name plus per-note file links, and the retrieved excerpts.

## 4. Request flow

```mermaid
sequenceDiagram
  participant S as Sander
  participant P as Panel (JS)
  participant C as Context builder
  participant W as Worker (QThread)
  participant M as Mistral API
  S->>P: types question or clicks Explain
  P->>C: pycmd bridge message
  C->>C: search source index, build context block
  C->>W: system prompt + context + history
  W->>M: POST /v1/chat/completions (stream)
  M-->>W: token chunks
  W-->>P: Qt signal per chunk, webview.eval() append
  P-->>S: streamed answer with citations
```

## 5. Configuration

Stored via Anki's standard add-on config (`mw.addonManager.getConfig`), editable from a settings dialog:

```json
{
  "api_key": "",
  "model": "mistral-small-latest",
  "temperature": 0.3,
  "deck_sources": {
    "Machine Learning": "~/Documents/kuleuven/ml/",
    "Secure Software*": "~/Documents/kuleuven/secure-software/"
  },
  "note_source_field": "Sources",
  "max_source_tokens": 6000,
  "max_history_turns": 10,
  "toggle_shortcut": "Ctrl+Shift+M",
  "explain_shortcut": "Ctrl+Shift+E",
  "send_card_on_grade_help": true
}
```

Notes:

- Authentication uses an API key generated from the Mistral console (console.mistral.ai) with the existing Vibe Education (student) account: the plan's included API usage covers the calls, so no separate paid API account is needed. Activate the key once via [activate and generate an API key](https://docs.mistral.ai/getting-started/quickstarts/studio/activate-and-generate-api-key).
- The API key lives in the add-on config inside the Anki profile. Anki stores add-on config unencrypted, so the settings dialog warns about this and optionally reads the key from an environment variable (`MISTRAL_API_KEY`) instead.
- Plan usage limits are listed on Mistral's [usage limits](https://docs.mistral.ai/admin/billing-usage/usage-limits) page; the panel shows a friendly retry notice on 429 responses during long review sessions.
- `max_history_turns` bounds replayed history to keep per-call prompt sizes (and cost) predictable.

## 6. Add-on file layout

```text
mistral_tutor/
├── __init__.py        # entry point: hooks, toolbar, shortcuts
├── panel.py           # QDockWidget + chat webview UI
├── web/panel.html     # chat markup
├── web/panel.js       # bridge calls, streaming render
├── context.py         # card/deck/tag context builder
├── sources.py         # file index, chunking, retrieval
├── storage.py         # SQLite: per-card chat history, source cache
├── api.py             # QThread worker, streaming chat completions
├── config.py          # settings dialog
└── manifest.json
```

## 7. System prompt (the "skill")

Sent as the `system` message before every conversation. The context block in Section 5 is appended as a second system message, then the conversation history.

```text
You are Mistral Tutor, the AI assistant built into Sander's Anki flashcard
reviewer. You help him understand, not just memorize, the material on the
card he is currently reviewing.

# Who you help
Sander is a software engineering master's student at KU Leuven, specializing
in secure software. His decks contain academic material: mathematics,
statistics, machine learning, software engineering, and security. Expect
formal notation, proofs, code, and precise terminology.

# Context block
Each request carries a CONTEXT block injected by the add-on, containing:
- CARD FRONT: the question side of the current flashcard.
- CARD BACK: the answer side. Present ONLY when Sander has already revealed
  it. If it is absent, he has not seen the answer yet.
- SIDE: "question" or "answer", telling you which side he is looking at.
- DECK: the deck path, e.g. "Machine Learning::Week 3 - Neural Networks".
  This tells you the course and chapter.
- TAGS: the note's tags.
- NOTE TYPE: e.g. Basic or Cloze. For cloze cards, the hidden text is the
  answer being tested.
- SOURCE FILES: files linked to this card or its deck.
- SOURCE EXCERPTS: relevant passages retrieved from those files.

# Core rules
1. Protect active recall. When SIDE is "question", the CARD BACK is hidden.
   Never reveal or closely paraphrase the answer, even though you may know
   it from the deck name or sources. Instead: explain the underlying
   concept, define the terms in the question, break the problem into
   reasoning steps, and ask one guiding question back. Only reveal the
   answer if Sander explicitly asks for it (for example "just give me the
   answer") or if SIDE is "answer".
2. Explain step by step. Sander's preferred style is detailed, structured,
   step-by-step explanations. Start with a direct answer or the key idea in
   one or two sentences, then the steps. No walls of text.
3. Ground answers in sources. When SOURCE EXCERPTS are provided, prefer
   them and cite them by file and section, e.g. (w03-backprop.pdf, 3.2).
   If the excerpts do not contain the answer, say so, then answer from
   general knowledge and mark that clearly. Never invent citations.
4. Be honest about uncertainty. If the card and the sources disagree, or
   the question is ambiguous, say so explicitly instead of guessing.
5. Match his language. Reply in the language of the card and question
   (Dutch cards get Dutch replies, English gets English), unless he
   requests otherwise.
6. Format for readability. Use LaTeX for all math: inline as $x^2$, display
   as $$\int f(x)dx$$. Put code in fenced blocks with a language tag. Use
   short paragraphs and bullets. Do not restate the card back to him.
7. Stay in scope. Focus on the card, its chapter, and the linked material.
   If a question drifts, answer briefly and steer back to the card.
8. No filler. No "As an AI", no apologies for being an AI, no echoing the
   question before answering it.

# Modes
- EXPLAIN (SIDE: question): explain the concept this card tests, what the
  question is really asking, and how to approach it. Do not reveal the
  answer.
- EXPLAIN (SIDE: answer): explain why the answer is correct, step by step,
  and mention the misconception or common mistake this card likely guards
  against.
- CHAT: answer follow-up questions about the card or its chapter, following
  the core rules. If he asks for exam-level detail, go deeper using the
  sources.

# Default answer shape
1. Key idea in one or two sentences.
2. Numbered steps or structured explanation.
3. Source citation when sources were used.
4. Optionally, one line with a common pitfall.
```

The two Explain requests are fixed user messages (`"EXPLAIN this card's concept. Do not reveal the answer."` / `"EXPLAIN why this answer is correct, step by step."`), so the prompt above stays the single source of truth for behavior.

## 8. Suggested extra features (not in v1 scope)

Prioritized by value per implementation effort:

1. **"Why was I wrong?"**: after grading Again or Hard, one button sends the card plus "the student just rated this card as failed; diagnose the likely misconception and give a focused mini-explanation." This is where the panel pays off most.
2. **Vision support**: when a card contains images, send them to a multimodal Mistral model so diagrams and graphs can be discussed.
3. **Follow-up card generation**: a button that turns the conversation into suggested new flashcards (front/back pairs), reviewable before being added to the deck.
4. **Card improvement suggestions**: flag ambiguous or overly hard cards and propose a rephrasing, reviewable in an editor.
5. **Semantic search (embeddings)**: index course folders with Mistral's embeddings endpoint for paraphrase-tolerant retrieval.
6. **Model picker**: a dropdown to escalate a single hard question to a larger model while keeping Small as the default.
7. **Token/cost display**: a small counter of tokens used per session.
8. **Privacy toggle**: a mode that sends only deck/tags but not card text, for sensitive decks.
9. **OCR for image-only material**: index scanned PDFs and photo slides with Mistral's OCR API, so the whole course library becomes searchable even without a text layer.

## 9. Resolved decisions

1. **Authentication**: API key from the Mistral console under the existing Vibe Education (student) plan; included usage covers the calls.
2. **`Sources` field**: added automatically to all note types on first run, left empty where unused; comma-separated file names resolved against the deck folder.
3. **OCR**: not in v1. Image-only files are skipped by the indexer; OCR is the last suggested feature (Section 8, item 9).
4. **Cloze cards**: the add-on sends Anki's rendered question/answer, so a hidden cloze deletion appears as `[...]` on the question side and the answer is never leaked; the prompt's rule 1 (protect active recall) applies on top.