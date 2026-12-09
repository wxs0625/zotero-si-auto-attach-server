from __future__ import annotations

import pytest

from app.config import Settings


@pytest.fixture(autouse=True)
def isolate_settings_from_host_dotenv(monkeypatch: pytest.MonkeyPatch):
    """Ensure tests never read the developer's local .env file."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
