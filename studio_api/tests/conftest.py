"""Shared fixtures: run the Studio API without auth unless a test opts back in.

Security tests re-enable auth with ``monkeypatch.setenv("STUDIO_AUTH", "on")``
and ``STUDIO_API_TOKENS``.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _studio_auth_off(monkeypatch):
    monkeypatch.setenv("STUDIO_AUTH", "off")
    monkeypatch.delenv("VERITASGRAPH_DB", raising=False)
