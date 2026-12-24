"""P10-02: every threat names a test that exists, or an accepted limit."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MODEL = REPO / "docs" / "security" / "threat-model.md"
REF = re.compile(r"`(tests/[\w/]+\.py)::(\w+)`")


def rows() -> list[str]:
    return [
        line
        for line in MODEL.read_text(encoding="utf-8").splitlines()
        if re.match(r"^\| [A-Z]\d+ \|", line)
    ]


def test_every_threat_has_a_proof_or_an_accepted_limit() -> None:
    found = rows()
    assert len(found) >= 30
    for line in found:
        proof = line.rstrip("|").rsplit("|", 1)[-1]
        assert REF.search(proof) or "Accepted:" in proof or "CI:" in proof, line


def test_every_named_test_exists() -> None:
    for path, name in REF.findall(MODEL.read_text(encoding="utf-8")):
        source = (REPO / path).read_text(encoding="utf-8")
        assert re.search(rf"^(async )?def {name}\(", source, re.M), f"{path}::{name}"


def test_ids_are_unique() -> None:
    ids = [line.split("|")[1].strip() for line in rows()]
    assert len(ids) == len(set(ids))


def test_ci_runs_the_audit_and_the_frozen_install() -> None:
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "uv sync --extra dev --frozen" in ci
    assert "pip-audit" in ci
