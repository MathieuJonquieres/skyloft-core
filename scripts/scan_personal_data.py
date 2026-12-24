"""Look for personal data and secrets in the repository, or in its whole history.

    uv run python scripts/scan_personal_data.py            # tracked files (CI)
    uv run python scripts/scan_personal_data.py --history  # every commit, plus authors

Exit 1 when something is found. Each finding prints ``path:line: kind`` and a hint; the
matched text itself is never printed, so the report is safe to paste or to keep in CI logs.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SKIP = {"uv.lock"}
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Windows user path", re.compile(r"[A-Za-z]:\\+Users\\+(?!Public\b|<)[\w.-]+")),
    ("home directory", re.compile(r"/home/(?!user\b|runner\b|<|\$)[a-z][\w-]*")),
    ("tailnet name", re.compile(r"\b[\w-]+\.ts\.net\b")),
    (
        "tailnet address",
        re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"),
    ),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{40,})")),
    ("API key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{24,}")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Tailscale key", re.compile(r"\btskey-[a-z]+-[A-Za-z0-9]{8,}")),
]
# Made-up values the docs and tests use on purpose.
ALLOW = {"100.64.0.0", "100.101.102.103"}
NOREPLY = ("@users.noreply.github.com", "noreply@github.com")


def findings_in(text: str) -> list[tuple[int, str]]:
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern in PATTERNS:
            if any(m.group(0) not in ALLOW for m in pattern.finditer(line)):
                found.append((number, kind))
    return found


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout


def scan_tree() -> list[str]:
    report = []
    for name in git("ls-files").splitlines():
        path = REPO / name
        if name in SKIP or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        report += [f"{name}:{line}: {kind}" for line, kind in findings_in(text)]
    return report


def scan_history() -> list[str]:
    report = []
    commit, name = "", ""
    for line in git("log", "--all", "-p", "--format=commit %H", "--no-color").splitlines():
        if line.startswith("commit "):
            commit = line.split()[1][:10]
        elif line.startswith("+++ "):
            name = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and Path(name).name not in SKIP:
            report += [f"{commit} {name}: {kind}" for _, kind in findings_in(line[1:])]
    emails = git("log", "--all", "--format=%H %ae%n%H %ce").splitlines()
    personal = {
        sha for sha, _, mail in (e.partition(" ") for e in emails) if not mail.endswith(NOREPLY)
    }
    if personal:
        report.append(
            f"{len(personal)} commit(s): author or committer email is not a noreply address"
        )
    return report


def main(argv: list[str]) -> int:
    history = "--history" in argv
    report = scan_history() if history else scan_tree()
    for item in report:
        print(item)
    if report:
        print(
            "  hint: replace with a placeholder (docs use 192.0.2.x, example.org, "
            "<user>); a secret that was ever committed must be rotated, then the "
            "history rewritten"
        )
        return 1
    print("no personal data found" + (" in history" if history else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
