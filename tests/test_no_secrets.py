"""The repository is public: no credential, real or fake-looking, may be written into a tracked file.

A made-up password in a test once raised a secret-scanner alert. Build such values at run time ("abcd" * 4) instead.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEXT = {".py", ".js", ".html", ".css", ".md", ".json", ".yaml", ".yml", ".toml", ".txt", ".webmanifest", ".example", ".sh", ".ps1", ""}

PATTERNS = {
    # password = "something"   /   password: "something"   /   "password": "something"
    "a literal password": re.compile(r"""(?i)(?:password|passwd|\bpwd)["']?\s*[:=]\s*["']([A-Za-z0-9!@#$%^&*+\-]{8,})["']"""),
    # input.value = "abcd efgh ijkl mnop" for a password field
    "an app password": re.compile(r"""(?i)(?:password|passwd)[^\n]{0,60}["']([a-z]{4}(?: [a-z]{4}){3})["']"""),
    "an OpenRouter key": re.compile(r"sk-or-v1-[0-9a-f]{20,}"),
    "a Telegram bot token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    "a signed token": re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}"),
    "a database address with a password": re.compile(r"postgres(?:ql)?://[^\s:/@\"'<{\[]+:[^\s@\"'<{\[$*]{6,}@(?!localhost|127\.0\.0\.1|h\b|host\b)[A-Za-z0-9.-]+\.[a-z]{2,}"),
}
# field names and prompts, not values
ALLOWED = {"current-password", "new-password", "password", "calendar-url", "email-password"}


def tracked() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=ROOT, capture_output=True, check=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git is not available")
    return [ROOT / line for line in out.splitlines() if line and not line.startswith(".enola/")]


def findings(text: str) -> list[tuple[str, int]]:
    found = []
    for name, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            value = match.group(1) if match.groups() else match.group(0)
            if value.lower() in ALLOWED:
                continue
            found.append((name, text.count("\n", 0, match.start()) + 1))
    return found


def test_no_tracked_file_contains_something_that_looks_like_a_credential():
    problems = []
    for path in tracked():
        if path.suffix.lower() not in TEXT or not path.is_file() or path.stat().st_size > 2_000_000 or path == Path(__file__).resolve():
            continue
        for name, line in findings(path.read_text(encoding="utf-8", errors="ignore")):
            problems.append(f"{path.relative_to(ROOT)}:{line} looks like {name}")
    assert not problems, "Build test values at run time instead:\n" + "\n".join(problems)


@pytest.mark.parametrize("sample", [
    "    password = " + '"' + "abcd" * 4 + '"',
    "{'password': '" + "Zx9!" * 3 + "'}",
    "box.querySelector('input[name=\"email-password\"]').value = \"" + " ".join(["abcd"] * 4) + '"',
    "key = sk-or-v1-" + "0f" * 20,
    "token " + "123456789:" + "A" * 35,
    "postgresql://admin:" + "s3cretpass" + "@db.example.com:5432/x",
])
def test_the_scanner_recognises_what_it_is_there_to_stop(sample):
    assert findings(sample), sample


@pytest.mark.parametrize("sample", [
    'password = "abcd" * 4', 'autocomplete="current-password"', "input('password', 'email-password', 'App password')",
    "TOKEN = \"test-token-123\"", "postgresql://u:p@db.x.supabase.co:5432/postgres", "data.get(\"password\")",
])
def test_ordinary_code_is_not_flagged(sample):
    assert not findings(sample), sample
