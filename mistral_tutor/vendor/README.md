# vendor/ — bundled third-party wheels

Anki bundles its own Python interpreter, so third-party packages cannot be
pip-installed system-wide for the add-on. Place the wheels for the add-on's
dependencies in this directory; `mistral_tutor/__init__.py` adds this
directory to `sys.path` on load.

## What is actually needed

The add-on's core features (chat, Explain, Markdown/text/Word/PowerPoint
sources) work on **every operating system with zero vendored dependencies**:
Word and PowerPoint files are parsed with the standard library (they are
ZIP archives of XML). Only two optional packages remain, and both are pure
Python, so their wheels work on any OS and any Python 3:

- `pypdf` — PDF text extraction (without it, PDFs are skipped gracefully)
- `keyring` — OS keychain storage for the Mistral API key (without it, the
  key comes from the `MISTRAL_API_KEY` environment variable or a
  gitignored `secrets.json` in the Anki profile folder)

## Install (any OS)

Run outside Anki, with the same Python version Anki bundles:

```bash
pip install --target mistral_tutor/vendor pypdf keyring
```

`pip install --target` unpacks the wheels directly, which is what the
add-on expects. Pure-Python wheels (`py3-none-any`) are portable: one
install works on Windows, macOS and Linux.

### Keychain notes per OS

- **Windows**: keyring needs `pywin32-ctypes` (pure Python):
  `pip install --target mistral_tutor/vendor pypdf keyring pywin32-ctypes`
- **macOS**: keyring's built-in backend uses the `security` command; no
  extra package needed.
- **Linux**: the Secret Service backend needs `secretstorage`/`jeepney`
  plus `cryptography`, which contains native code built per OS and Python
  version. If that is too much hassle, skip keyring entirely — the
  environment variable or `secrets.json` fallback works everywhere.

## Warning about foreign binaries

Native binaries (`.so`/`.pyd`/`.dylib`/`.dll`) in this directory built for
a different OS or Python version cannot load. The add-on prints a warning
at startup listing them; delete the foreign binaries and reinstall with
the command above. Wheel files (`*.whl`) are gitignored for a public repo.
