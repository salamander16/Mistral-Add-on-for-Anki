"""API-key leakage guards (design doc section 5): the add-on is developed
in a public repo, so these tests fail if a key could be committed or leaked.

All key-like strings in the test suite itself are explicitly fake; the
scanner below allowlists values marked as fake/test/example.
"""

import os
import re
import subprocess

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Assignment of a quoted literal to a key/secret/token/password-like name.
ASSIGNMENT_RE = re.compile(
    r"(?i)(api[_-]?key|secret|token|password|passwd|credential)[A-Za-z0-9_]*"
    r"\s*[:=]\s*[\"']([^\"']{8,})[\"']"
)
# Long high-entropy-ish alphanumeric tokens (possible keys), excluding hex
# hashes and obvious identifiers.
TOKEN_RE = re.compile(r"\b[A-Za-z0-9]{32,}\}\b")
ALLOWLIST_MARKERS = ("fake", "test", "example", "masked", "redacted", "placeholder", "xxx")

SKIP_DIRS = {".git", ".vibe", "__pycache__", ".pytest_cache", "vendor"}
TEXT_EXTENSIONS = {".py", ".md", ".json", ".js", ".html", ".puml", ".txt", ".cfg", ".toml"}


def iter_repo_files():
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for filename in filenames:
            path = os.path.join(dirpath, filename)
            ext = os.path.splitext(filename)[1].lower()
            if ext in TEXT_EXTENSIONS or filename in (".gitignore", "manifest.json"):
                yield path


def is_allowlisted(value: str) -> bool:
    lowered = value.lower()
    return any(marker in lowered for marker in ALLOWLIST_MARKERS)


def test_scanner_negative_control_catches_planted_key():
    """Negative control: the scanner must flag a synthetic key assignment.
    The planted pattern is built at runtime so no key-like literal (and no
    self-matching assignment pattern) is stored in this repository."""
    planted_value = "K7" + "xY9" * 11  # 35-char mixed alphanumeric
    keyword = "api" + "_key"  # dynamic: avoids this file matching its own scanner
    planted_source = keyword + ' = "' + planted_value + '"' + "\n"
    matches = [
        m for m in ASSIGNMENT_RE.finditer(planted_source) if looks_like_secret_value(m.group(2))
    ]
    assert matches, "scanner failed to flag a planted key assignment"


def test_gitignore_protects_secrets_files():
    gitignore = os.path.join(REPO_ROOT, ".gitignore")
    assert os.path.isfile(gitignore), ".gitignore must exist (design doc section 5)"
    with open(gitignore, encoding="utf-8") as handle:
        content = handle.read()
    assert "secrets.json" in content
    assert ".env" in content
    assert "*.pem" in content


@pytest.mark.parametrize("name", ["secrets.json", ".env", "key.pem"])
def test_git_check_ignore_covers_secret_paths(name):
    result = subprocess.run(
        ["git", "check-ignore", name],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"{name} is NOT gitignored: {result.stderr}"


def test_no_secret_files_present_in_repo():
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for filename in filenames:
            assert filename not in ("secrets.json", ".env"), (
                f"secret file present in repo tree: {os.path.join(dirpath, filename)}"
            )
            assert not filename.endswith(".pem"), f"PEM file in repo tree: {filename}"


def looks_like_secret_value(value: str) -> bool:
    """Filter out false positives: filenames, paths and prose are not keys."""
    if is_allowlisted(value):
        return False
    if "/" in value or "\\" in value or " " in value:
        return False
    if re.search(r"\.(json|env|pem|txt|md|py|js|html)$", value, re.IGNORECASE):
        return False
    return True


def test_no_hardcoded_key_assignments_in_repo_files():
    offenders = []
    for path in iter_repo_files():
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                content = handle.read()
        except OSError:
            continue
        for match in ASSIGNMENT_RE.finditer(content):
            value = match.group(2)
            if looks_like_secret_value(value):
                offenders.append(f"{os.path.relpath(path, REPO_ROOT)}: {match.group(0)!r}")
    assert offenders == [], "possible hardcoded secrets:\n" + "\n".join(offenders)


def test_no_high_entropy_tokens_in_addon_source():
    """Scan the add-on source for long random-looking tokens that could be
    API keys. Hex digests and allowlisted values are excluded."""
    offenders = []
    addon_dir = os.path.join(REPO_ROOT, "mistral_tutor")
    for dirpath, dirnames, filenames in os.walk(addon_dir):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for filename in filenames:
            if not filename.endswith(".py"):
                continue
            path = os.path.join(dirpath, filename)
            with open(path, encoding="utf-8", errors="replace") as handle:
                content = handle.read()
            for match in TOKEN_RE.finditer(content):
                token = match.group(0)
                if re.fullmatch(r"[0-9a-f]{32,}", token):
                    continue  # hex hash, not a key
                if is_allowlisted(token):
                    continue
                offenders.append(f"{filename}: {token[:8]}…")
    assert offenders == [], "possible embedded keys:\n" + "\n".join(offenders)


def test_config_module_has_no_key_constant():
    from mistral_tutor import config as config_module

    for name in dir(config_module):
        if name.upper() == name and ("KEY" in name or "SECRET" in name or "TOKEN" in name):
            value = getattr(config_module, name)
            # Constant *names* like KEYRING_SERVICE are fine; constant *values*
            # must not look like keys.
            if isinstance(value, str) and len(value) >= 16 and not is_allowlisted(value):
                # Known safe constants:
                assert name in ("KEYRING_SERVICE", "KEYRING_USERNAME", "ENV_VAR"), (
                    f"suspicious module constant {name}"
                )


def test_worker_source_never_logs_headers_or_key():
    """The worker must not print/log the Authorization header or the key,
    and must redact the key from transport error messages."""
    path = os.path.join(REPO_ROOT, "mistral_tutor", "api.py")
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    assert "print(" not in source
    assert "logging" not in source
    # The Authorization header is constructed exactly once, for the HTTPS call.
    assert source.count('"Authorization"') == 1
    # Both transport exception paths redact the key before emitting signals.
    assert 'redact_secret(f"Connection to Mistral failed' in source
    assert 'redact_secret(f"Streaming from Mistral failed' in source
