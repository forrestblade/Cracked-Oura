"""Local BLE ring integration (ringlink/): status + manual sync trigger.

The ring is connect-on-demand BLE — there is no persistent connection. The
sync pipeline (ringlink/sync_ring.py, its own py3.10 venv for the Nordic
dongle driver) writes ringlink/ring_status.json at every stage; this router
exposes it plus a manual sync trigger for the frontend indicator.
"""

import json
import logging
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException

from backend.src.pyexe import pid_alive, venv_python
from backend.src.sync_lock import (
    LOCK_FILE_NAME, SKIP_FILE_NAME, lock_held,
)

logger = logging.getLogger("RingLink")

ring_router = APIRouter()

# backend/src/api/ring.py -> repo root -> ringlink/. The relative walk breaks
# in a frozen (PyInstaller) build, so allow an env/config override.
_default_ringlink = Path(__file__).resolve().parents[3] / "ringlink"
RINGLINK = Path(os.environ.get("RINGLINK_DIR", str(_default_ringlink)))
STATUS_FILE = RINGLINK / "ring_status.json"
LOCK_FILE = RINGLINK / LOCK_FILE_NAME
SKIP_FILE = RINGLINK / SKIP_FILE_NAME
SYNC_SCRIPT = RINGLINK / "sync_ring.py"
# ringlink's own venv (py3.10 for the Nordic dongle driver). RINGLINK_PYTHON
# overrides; see backend/src/pyexe.py for the lookup order.
RINGLINK_VENV = RINGLINK / "venv310"
RINGLINK_PYTHON_ENV = "RINGLINK_PYTHON"


def ringlink_python() -> Path | None:
    """Interpreter for sync_ring.py, resolved per call (env may change).

    Only RINGLINK_PYTHON or venv310's own python: the backend's interpreter
    has no BLE dongle driver, and counting it would show the ring indicator
    and Sync button to everyone who only imports Oura export ZIPs.
    """
    return venv_python(RINGLINK_VENV, RINGLINK_PYTHON_ENV, fallback=False)


def _sync_available() -> bool:
    py = ringlink_python()
    return SYNC_SCRIPT.exists() and py is not None and py.exists()

HEARTBEAT_STALE_S = 240  # status not updated for this long = wedged


def _read_status() -> dict:
    try:
        return json.loads(STATUS_FILE.read_text())
    except Exception:
        return {}


def _read_skip() -> dict | None:
    try:
        return json.loads(SKIP_FILE.read_text())
    except Exception:
        return None


def _daemon_alive() -> bool:
    lock = RINGLINK / ".daemon.lock"
    if not lock.exists():
        return False
    try:
        return pid_alive(int(lock.read_text().strip()))
    except Exception:
        return False


def _probe_lock() -> tuple[bool, str | None]:
    """(a run holds the sync lock, why the lock file cannot be opened).
    A lock file the backend cannot open, a sync run cannot open either."""
    try:
        return lock_held(LOCK_FILE), None
    except OSError as e:
        return False, f"cannot open the sync lock {LOCK_FILE}: {e.strerror or e}"


@ring_router.get("/api/ring/status")
def ring_status():
    """Current ring link state for the UI indicator."""
    st = _read_status()
    lock_active, lock_error = _probe_lock()
    if st.get("state") == "syncing" and not lock_active:
        # A run writes its last status before it lets go of the lock, so
        # read again: one that just finished now says idle.
        st = _read_status()
    # state=syncing with nobody holding the lock: the run died before it
    # could write its result (killed, or a crash the run could not catch).
    killed = (st.get("state") == "syncing" and not lock_active
              and lock_error is None)

    heartbeat_fresh = False
    if st.get("updated_at"):
        try:
            hb = datetime.fromisoformat(st["updated_at"])
            heartbeat_fresh = (
                datetime.now(timezone.utc) - hb
            ).total_seconds() < HEARTBEAT_STALE_S
        except ValueError:
            pass

    live = st.get("state") == "live" and _daemon_alive()
    # One-shot syncs cannot run while the lock file cannot be opened; the
    # live daemon does not use it.
    lock_broken = lock_error is not None and not live
    live_connected = (
        live and heartbeat_fresh and st.get("phase") in ("live", "ingesting")
    )
    wedged = (
        (st.get("state") == "syncing" and lock_active)
        or (st.get("state") == "live" and _daemon_alive())
    ) and not heartbeat_fresh
    # Hunting = daemon alive but the ring's radio is between advertising
    # waves (normal while worn — it can nap for many minutes). This is NOT
    # "syncing": surfacing every connect/reconnect_wait flip made the
    # indicator flap. Data is never lost; the ring buffers and back-fills.
    hunting = (
        live and heartbeat_fresh
        and st.get("phase") in ("connecting", "retry_wait",
                                "reconnect_wait", "dongle_reset")
    )
    syncing = (
        st.get("state") == "syncing" and lock_active and heartbeat_fresh
    ) or (live and heartbeat_fresh and not live_connected and not hunting)

    # Derive a coarse indicator the frontend can color directly.
    last_sync = st.get("last_sync_time")
    stale = True
    if last_sync:
        try:
            dt = datetime.fromisoformat(last_sync)
            stale = (datetime.now(timezone.utc) - dt).total_seconds() > 40 * 60
        except ValueError:
            pass

    if wedged or killed or lock_broken:
        indicator = "error"
    elif live_connected:
        indicator = "ok"  # persistent link up, data flowing
    elif syncing:
        indicator = "syncing"
    elif hunting:
        indicator = "waiting"  # daemon fine; ring radio napping (dock to catch)
    elif st.get("last_sync_ok") and not stale:
        indicator = "ok"  # synced within ~2 scheduled cycles
    elif st.get("last_sync_ok") and stale:
        indicator = "stale"  # was fine, but no recent sync
    else:
        indicator = "error"

    return {
        "available": _sync_available(),
        "indicator": indicator,
        "syncing": syncing,
        "waiting": hunting,
        "live": live_connected,
        "phase": st.get("phase"),
        "attempt": st.get("attempt"),
        "battery": st.get("battery"),
        "last_seen": st.get("last_seen"),
        "last_sync_ok": st.get("last_sync_ok"),
        "last_sync_time": last_sync,
        "last_frames": st.get("last_frames"),
        "last_error": (
            "sync process wedged (no heartbeat)"
            if wedged
            else lock_error
            if lock_broken
            else "the last sync stopped without finishing (killed or "
            f"crashed) in phase {st.get('phase') or 'unknown'}"
            if killed
            else st.get("last_error")
        ),
        "updated_at": st.get("updated_at"),
        # Why the last sync since the current/last run started did nothing,
        # e.g. {"reason": "busy", "detail": ..., "at": ...}; None if none.
        "last_skip": _read_skip(),
    }


@ring_router.post("/api/ring/sync")
def ring_sync():
    """Manual 'Sync now': spawn the sync pipeline detached (it self-locks)."""
    if not _sync_available():
        raise HTTPException(status_code=503, detail="ringlink not installed")
    if _daemon_alive():
        st = _read_status()
        if st.get("connected"):
            return {"message": "Ring is live — already syncing automatically."}
        return {"message": "Ring is napping — dock it ~5 s to sync now."}
    held, lock_error = _probe_lock()
    if lock_error is not None:
        raise HTTPException(status_code=503, detail=lock_error)
    if held:
        raise HTTPException(status_code=409, detail="sync already running")
    try:
        # A statement-level platform check lets type checkers skip the
        # Windows-only constant on other platforms.
        if sys.platform == "win32":
            creation = subprocess.CREATE_NO_WINDOW
        else:
            creation = 0
        with (RINGLINK / "sync.log").open("a") as log:
            subprocess.Popen(
                [str(ringlink_python()), "-u", str(SYNC_SCRIPT)],
                cwd=str(RINGLINK),
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=creation,
            )
    except Exception as e:
        logger.error(f"Failed to spawn ring sync: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    return {"message": "sync started"}
