# vendor/ — bundled third-party wheels

Anki bundles its own Python interpreter, so third-party packages cannot be
pip-installed system-wide for the add-on. Place the wheels for the add-on's
dependencies in this directory; `mistral_tutor/__init__.py` adds this
directory to `sys.path` on load.

Required wheels (with their own dependencies):

- `keyring` — OS keychain storage for the Mistral API key (design doc §5)
- `pypdf` — PDF text extraction
- `python-pptx` — PowerPoint text extraction
- `python-docx` — Word text extraction

Example (run outside Anki, with the same Python version Anki bundles):

```bash
pip download --dest mistral_tutor/vendor keyring pypdf python-pptx python-docx
```

Wheel files (`*.whl`) are normally gitignored for a public repo; unzip them
into this directory instead if you want them to work from a plain folder
install (`pip install --target mistral_tutor/vendor ...`).
