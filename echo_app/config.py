# SPDX-License-Identifier: Apache-2.0
# Modified for the optional Sophrometis Light preview.
"""Settings, the data folder and the memory store that every module shares."""
import os
import sys
from pathlib import Path

from mnema_light import MnemaLight

MAX_MESSAGE_LENGTH = 2000
RATE_LIMIT_SECONDS = 3
SESSION_TIMEOUT_MINUTES = 60
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = os.environ.get("ECHO_GROQ_MODEL") or "openai/gpt-oss-120b"
PORT = 5000

BACKGROUND_COGNITION_MIN_MESSAGES = 6
MEMORY_EXTRACTION_COOLDOWN_SECONDS = 300
DREAM_COOLDOWN_SECONDS = 3600
CHAT_FACT_BUDGET = 4000  # Characters of keys and values sent with each chat message.
MAX_CLAIM_CHECKS = 2
JUDGE_FACT_LIMIT = 12
CLAIM_CHECK_TIMEOUT_SECONDS = 6
JUDGE_MESSAGE_LIMIT = 6  # Mistikguard's judge reads only this many recent messages.

# The folder of echo.py, one level above this package. Portable installs keep their database there.
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def memory_directory():
    override = os.environ.get("ECHO_DATA_DIR")
    if override:
        return Path(override).expanduser()
    # Existing portable installations keep their memory when the app is upgraded in place.
    nearby = Path(BASE_DIR)
    if any((nearby / name).is_file() for name in
           ("echo_mnema_light.sqlite3", "echo_long_memory.json", "echo_dreams.json")):
        return nearby
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "echo-mistik"


SL08 = os.environ.get("ECHO_SOPHROMETIS_LIGHT") == "1"
if SL08 and not os.environ.get("ECHO_DATA_DIR"):
    raise RuntimeError("Sophrometis Light requires a separate ECHO_DATA_DIR")
DATA_DIR = memory_directory()

echo_memory = MnemaLight(DATA_DIR)
