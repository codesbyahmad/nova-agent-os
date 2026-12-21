"""Shared pytest configuration for the N.O.V.A. Agent OS offline test suite."""

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HUB_DIR = REPO_ROOT / "hub"
if str(HUB_DIR) not in sys.path:
    sys.path.insert(0, str(HUB_DIR))

# Pre-v5 legacy tests target removed JSON endpoints and fail at import time.
collect_ignore_glob = ["legacy/*"]

# Headless Qt for HUD geometry tests; never auto-connect to a live Hub.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NOVA_HUD_AUTOCONNECT", "0")


@pytest.fixture(autouse=True)
def isolated_nova_env(tmp_path, monkeypatch):
    """Keep every test offline and isolated from hub/.env and live user state."""
    monkeypatch.setenv("CHROMA_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("NOVA_LEARNING_FILE", str(tmp_path / "nova_learning.json"))
    monkeypatch.setenv("NOVA_ACCESS_TOKEN", "")
    monkeypatch.setenv("GEMINI_API_KEY", "offline-test-dummy-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    # Empty-but-set values prevent load_dotenv() in main.py from importing real
    # developer credentials out of hub/.env into the test process.
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "")
    monkeypatch.setenv("OPENCODE_BASE_URL", "")
    monkeypatch.setenv("DEEPSEEK_MODEL", "")
    monkeypatch.setenv("NOVA_MODEL_PROVIDER", "auto")
    monkeypatch.setenv("NOVA_CORS_ORIGINS", "")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    yield
