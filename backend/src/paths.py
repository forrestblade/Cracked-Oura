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


def _make_private_dir(path: Path, tighten_existing: bool) -> None:
    """Create `path` readable by its owner only (0700): it holds the health
    database, the log and the Claude tokens. With tighten_existing, a folder
    an older version made with default permissions is narrowed too; if that
    chmod fails the folder is kept and a warning logged. POSIX modes only;
    on Windows the folder sits in the user's own profile."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "posix" or not tighten_existing:
        return
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        try:
            path.chmod(mode & 0o700)
        except OSError as e:
            # The folder is there and usable; moving to the fallback would
            # hide the user's database. Keep it and say why it is not private.
            logger.warning(
                f"Could not make {path} private (mode {mode:o} kept): {e}"
            )


def get_user_data_dir() -> Path:
    """
    Returns the user data directory, creating it if needed (mode 0700). Call
    this at runtime (app startup, before a write), never at import time.
    A folder chosen with $CRACKED_OURA_DATA_DIR keeps the mode it already has.
    """
    path = user_data_dir()

    try:
        _make_private_dir(path, tighten_existing=not os.getenv(DATA_DIR_ENV))
    except Exception as e:
        # Fallback to home/cracked_oura just in case
        fallback = Path.home() / ".cracked_oura"
        logger.warning(
            f"Failed to create user data dir at {path}. Falling back to {fallback}. Error: {e}"
        )
        path = fallback
        try:
            _make_private_dir(path, tighten_existing=True)
        except Exception:
            pass  # Last resort

    return path
