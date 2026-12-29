"""Shared by every test: nothing here may ask a real DNS server."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def no_dns(monkeypatch) -> None:
    monkeypatch.setattr("skyloft.deploy.resolve_host", lambda _name: [])
