import os
import sys
import logging
from pathlib import Path

logger = logging.getLogger("Paths")

APP_NAME = "CrackedOura"
# Set this to put all app data (database, config, logs, tokens) somewhere
# else, e.g. a temp folder in tests.
DATA_DIR_ENV = "CRACKED_OURA_DATA_DIR"


def user_data_dir() -> Path:
    """
    Returns the platform-specific user data directory without creating it.
    - $CRACKED_OURA_DATA_DIR when set
    - Windows: %APPDATA%/CrackedOura, or ~/AppData/Roaming/CrackedOura (where
      %APPDATA% normally points) when it is unset or empty
    - macOS: ~/Library/Application Support/CrackedOura
    - Linux: ~/.local/share/CrackedOura
    """
    override = os.getenv(DATA_DIR_ENV)
    if override:
        return Path(override)
    if sys.platform == "win32":
        appdata = os.getenv("APPDATA")
        if appdata:
            return Path(appdata) / APP_NAME
        return Path.home() / "AppData" / "Roaming" / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    # Linux / Fallback
    return Path.home() / ".local" / "share" / APP_NAME


def get_user_data_dir() -> Path:
    """
    Returns the user data directory, creating it if needed. Call this at
    runtime (app startup, before a write), never at import time.
    """
    path = user_data_dir()

    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        # Fallback to home/cracked_oura just in case
        fallback = Path.home() / ".cracked_oura"
        logger.warning(
            f"Failed to create user data dir at {path}. Falling back to {fallback}. Error: {e}"
        )
        path = fallback
        try:
            path.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass  # Last resort

    return path
