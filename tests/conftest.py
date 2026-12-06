"""Shared pytest fixtures for DriftOps.

Keeps the suite hermetic: tests must never pick up a real GitHub token or
webhook secret from the developer's shell or local .env file. Environment
variables take priority over .env in pydantic-settings, so pinning them here
is enough.
"""

import pytest

from src.config import get_settings

TEST_WEBHOOK_SECRET = "test-webhook-secret"


@pytest.fixture(autouse=True)
def _hermetic_settings(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "mock_token")
    monkeypatch.setenv("DRIFTOPS_WEBHOOK_SECRET", TEST_WEBHOOK_SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
