"""Shared pytest fixtures ensuring 100% offline, clean-clone test isolation.

Guarantees that `uv run pytest -q` passes out of the box with zero `.env` file,
zero `MISTRAL_API_KEY`, zero live Slack credentials, and zero pollution of `./data/staffing.db`.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.core.config import get_settings
from backend.core.llm import is_mistral_configured


@pytest.fixture(autouse=True)
def _isolate_offline_test_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Provide safe offline defaults before any test or fixture runs."""
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "pytest_default.db"))
    monkeypatch.setenv("MISTRAL_DOMAIN_MODEL", "mistral-5-flash")
    monkeypatch.setenv("SLACK_BOT_TOKEN", "")
    monkeypatch.setenv("SLACK_APP_TOKEN", "")

    # Offline CI tests stub agent `.run()` methods but still instantiate agent classes;
    # supply a dummy key when unset/placeholder so `create_mistral_client()` succeeds offline.
    get_settings.cache_clear()
    if not is_mistral_configured():
        monkeypatch.setenv("MISTRAL_API_KEY", "offline-ci-dummy-key")
    get_settings.cache_clear()

    yield

    get_settings.cache_clear()
