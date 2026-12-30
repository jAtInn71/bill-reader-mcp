import io
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def clean_settings(tmp_path, monkeypatch):
    """Every test gets its own empty data folder and no real keys."""
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "APP_PASSWORD", "MCP_TOKEN", "ONLINE", "INBOX_DIR"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("MAX_AI_READS_PER_DAY", "100")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


@pytest.fixture
def photo():
    def make(color="white"):
        buffer = io.BytesIO()
        Image.new("RGB", (60, 80), color).save(buffer, "JPEG")
        return buffer.getvalue()
    return make
