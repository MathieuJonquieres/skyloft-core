"""The plan overview is generated from the headings; a stale file fails CI."""

from __future__ import annotations

from scripts.plan_status import STATUS_PATH, build_status


def test_status_matches_the_step_headings():
    assert STATUS_PATH.read_text(encoding="utf-8").rstrip() == build_status().rstrip()


def test_plan_has_no_unknown_dependencies_or_cycles():
    rendered = build_status()

    assert "## Warnings" not in rendered
