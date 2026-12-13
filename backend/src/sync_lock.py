"""The one-shot sync lock, shared by the backend and ringlink/sync_ring.py.

Both sides read the stale limit from here, so "Sync now" never says
"started" for a run that then finds the lock still held and skips.
Stdlib only: sync_ring.py imports this from ringlink's own venv.
"""
from __future__ import annotations

import time
from pathlib import Path

# A lock older than this belongs to a crashed run and may be broken. A
# healthy run takes under 3 min, but a Windows dongle reset can wait about
# 6.5 min for the reset task, plus two connect cycles of about 90 s; a
# shorter limit would let a second run fight the first for the dongle.
LOCK_STALE_S = 900

# Written by sync_ring.py when a run skips, read by GET /api/ring/status.
SKIP_FILE_NAME = "sync_skip.json"


def lock_age(lock_dir: Path) -> float | None:
    """Seconds since the lock was taken, or None when there is no lock."""
    try:
        return time.time() - lock_dir.stat().st_mtime
    except FileNotFoundError:
        return None


def lock_held(lock_dir: Path) -> bool:
    """True while a live (not stale) run holds the lock."""
    age = lock_age(lock_dir)
    return age is not None and age < LOCK_STALE_S
