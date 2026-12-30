"""Settings, read from environment variables or a .env file."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def data_dir() -> Path:
    path = Path(os.getenv("DATA_DIR") or ROOT / "data").expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def inbox_dir() -> Path:
    path = Path(os.getenv("INBOX_DIR") or data_dir() / "inbox").expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def model() -> str:
    return os.getenv("BILL_MODEL") or "claude-opus-5-6"


def max_reads_per_day() -> int:
    return int(os.getenv("MAX_AI_READS_PER_DAY") or 100)


def app_password() -> str:
    return os.getenv("APP_PASSWORD") or ""


def mcp_token() -> str:
    return os.getenv("MCP_TOKEN") or ""


def online() -> bool:
    """True on a server (set in the Dockerfile): a password is then mandatory."""
    return os.getenv("ONLINE") == "1"
