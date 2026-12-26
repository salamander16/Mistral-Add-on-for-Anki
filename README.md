# Mistral Tutor

An [Anki](https://apps.ankiweb.net/) add-on that adds an AI tutor sidebar to the
reviewer, powered by the [Mistral](https://mistral.ai/) Chat Completions API. It
helps you *understand* a card — not just memorize it — by explaining concepts,
answering follow-up questions, and grounding answers in your own course material.

## Features

- **Side panel chat** — a docked panel next to the reviewer with a streaming
  chat UI (Markdown + LaTeX/math rendered offline via a vendored MathJax bundle).
- **Explain button** — one click (or `Ctrl+Shift+E`) generates a step-by-step
  explanation of the current card. Explanations are generated once, stored
  locally, and served instantly on later presses; **Regenerate** forces a fresh
  one. Explain never makes an API call when a stored explanation exists.
- **Active-recall protection** — while you are looking at the *question* side,
  the answer is hidden from the model and it is instructed not to reveal it.
  Cloze deletions stay hidden because the add-on reads Anki's *rendered* card
  sides, never raw note fields.
- **Source grounding** — link course files (PDF, PowerPoint, Word, Markdown,
  text) to a card or a whole deck; relevant passages are retrieved and cited in
  answers. Retrieval is scoped to the card's own sources.
- **Private by design** — the API key lives in your OS keychain (or an env var /
  gitignored file), never in the add-on config or the repository. Chat history,
  explanations and the source cache live in your Anki **profile folder**, so
  add-on updates never wipe them.

## Installation

1. Copy (or symlink) the `mistral_tutor/` directory into your Anki add-ons
   folder (`Tools → Add-ons → Open Add-ons Folder` in Anki).
2. Restart Anki.

There is **no build step** and **no required third-party dependency**: Word and
PowerPoint sources are parsed with the Python standard library, so the core
features work on every operating system with Anki's bundled Python alone.

Two *optional* pure-Python packages unlock extra features (see
[`mistral_tutor/vendor/README.md`](mistral_tutor/vendor/README.md)):

| Package  | Enables | Without it |
|----------|---------|------------|
| `pypdf`  | PDF text extraction | PDFs are skipped gracefully |
| `keyring`| OS-keychain API-key storage | key comes from `MISTRAL_API_KEY` or `secrets.json` |

```bash
pip install --target mistral_tutor/vendor pypdf keyring
```

## Setup

1. Open the panel (`Ctrl+Shift+M`) and click the **settings** button (gear), or
   use the add-ons list **Config** button.
2. Paste your [Mistral API key](https://console.mistral.ai/) and press **Save key
   to OS keychain**. The key is stored in your OS keychain; it is never written
   to the add-on config or shown again.
3. Optionally map decks to source folders (**Add source directory…**) so answers
   can cite your course material.

### API key resolution order

1. OS keychain (via the `keyring` package),
2. the `MISTRAL_API_KEY` environment variable,
3. a gitignored `secrets.json` in the Anki profile folder (`chmod 600` on POSIX).

## Configuration

Editable in the settings dialog (persisted via Anki's add-on config):

| Option | Default | Meaning |
|--------|---------|---------|
| `model` | `mistral-small-latest` | Mistral model to call |
| `temperature` | `0.3` | Sampling temperature |
| `deck_sources` | `{}` | Map of deck name (or `"History*"` wildcard) → source folder |
| `note_source_field` | `"Sources"` | Note field holding per-card source paths |
| `max_source_tokens` | `6000` | Token budget for retrieved source excerpts |
| `max_history_turns` | `6` | Chat turns replayed with each request |
| `toggle_shortcut` | `Ctrl+Shift+M` | Show/hide the panel |
| `explain_shortcut` | `Ctrl+Shift+E` | Explain the current card |
| `system_prompt` | `""` | Override the built-in tutor prompt (empty = default) |

Deck→folder resolution is **hierarchical**: the nearest mapped ancestor deck
wins, and at each level an exact name match is tried before wildcards. A card's
own `Sources` field (files and/or folders; absolute, `~`, or relative to the deck
folder) overrides the deck mapping.

## How it works

```
Reviewer card ──► ContextBuilder ──► CONTEXT block ──► MistralWorker (QThread)
                     │                    (system msg)        │  stream=True
                     ▼                                        ▼
               SourceIndex ◄── SourceCache (SQLite)     tokenReceived ──► panel
               (chunk+search)                            requestFinished ─► storage
```

- **`__init__.py`** — entry point; wires the reviewer hooks, toolbar button,
  shortcuts, panel, worker and stores, and implements the Explain flow.
- **`api.py`** — `MistralWorker`, a background `QThread` that assembles the
  messages, calls the API with `stream=True`, and emits tokens via Qt signals.
  Retries HTTP 429 with exponential backoff. The API key is used only in the
  `Authorization` header and is redacted from all error messages.
- **`context.py`** — builds the `CONTEXT` block (card front/back, deck, tags,
  note type, source files/excerpts) from a thread-safe snapshot of the card.
- **`sources.py`** — extracts text (stdlib OOXML for DOCX/PPTX, `pypdf` for PDF,
  plain read for MD/TXT), chunks it (~1000 tokens), and retrieves excerpts by
  keyword overlap.
- **`storage.py`** — SQLite persistence: chat history (per card), stored
  explanations (per card+side), and the source cache (keyed by file content
  hash, so unchanged files are never re-extracted).
- **`config.py`** — config object + settings dialog + API-key resolution.
- **`panel.py`** — the docked chat panel (webview) and its open/closed logic.
- **`web/`** — the panel UI (`panel.html` + `panel.js`, no build step) with the
  MathJax bundle inlined at load.

All heavy work (source indexing, context rendering, HTTP) runs on the worker
thread; only Anki object access stays on the GUI thread, so reviewing never
freezes.

## Development

### Running the tests

```bash
python3 -m pytest tests/ -q                 # full suite (no Anki required)
node tests/panel_smoke.js                   # JS panel smoke test
```

With coverage (uses the project venv if present):

```bash
.venv/bin/python -m pytest tests/ -q --cov=mistral_tutor --cov-report=term-missing
```

The suite runs **outside Anki**: modules guard their `aqt`/Qt imports, and pure
logic is unit-tested with duck-typed fakes (`tests/fakes.py`). Qt-dependent
classes (the panel and settings dialog) are tested against lightweight stub
`aqt` modules (`tests/qt_stubs.py`). A Qt smoke test that needs Anki's bundled
Python is documented in `tests/api_qt_smoke.py`.

### Conventions

- Diagnostics print to **stdout, never stderr** — Anki replaces `sys.stderr`
  and a write there triggers Anki's generic startup error dialog.
- No secrets in code or tests; `tests/test_leakage.py` scans for key leakage.
- User data (SQLite DB, `secrets.json`) lives in the Anki **profile folder**,
  not the add-on folder (which Anki wipes on update).

## License

Personal project. The vendored MathJax bundle retains its own license (Apache-2.0).
