"""Smoke tests: the package imports outside Anki and the manifest is valid."""

import json
import os


def test_package_imports_without_anki():
    import mistral_tutor

    assert mistral_tutor.ANKI_AVAILABLE is False
    # The Anki-only entry point must not have instantiated anything.
    assert mistral_tutor._addon is None


def test_all_modules_import():
    from mistral_tutor import api, config, context, panel, sources, storage  # noqa: F401


def test_manifest_is_valid_json_with_required_fields():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "mistral_tutor", "manifest.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    assert manifest["package"] == "mistral_tutor"
    assert manifest["name"]


def test_web_assets_exist():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    web = os.path.join(root, "mistral_tutor", "web")
    assert os.path.isfile(os.path.join(web, "panel.html"))
    assert os.path.isfile(os.path.join(web, "panel.js"))
    with open(os.path.join(web, "panel.html"), encoding="utf-8") as handle:
        html = handle.read()
    assert "/* INLINE_PANEL_JS */" in html  # panel.py inlines the JS here


def test_panel_html_is_theme_aware():
    """Regression test for the white-on-cream bug: the panel must style
    itself with Anki's theme variables (--fg, --canvas, ...) instead of
    hardcoded light backgrounds that become unreadable in dark mode."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "mistral_tutor", "web", "panel.html"), encoding="utf-8") as handle:
        html = handle.read()
    assert "var(--fg" in html
    assert "var(--canvas" in html
    assert "#fff8e1" not in html  # the hardcoded cream background that broke dark mode
