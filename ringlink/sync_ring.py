#!/usr/bin/env python3
"""One-shot ring sync with status reporting (runs in ringlink/venv310).

Single BLE connection: battery + time-sync + event drain, then decode ->
export -> ingest into Cracked-Oura's SQLite DB. Writes ring_status.json at
every stage so the backend/frontend can show a live connection indicator.

Called by: Task Scheduler (every 15 min via sync_dashboard.sh) and
POST /api/ring/sync (manual "Sync now" button).
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# Repo root, for the lock settings shared with the backend (stdlib only).
sys.path.insert(1, str(HERE.parent))

from pyexe import pid_alive  # noqa: E402,F401  (ring_daemon imports it from here)
from backend.src.sync_lock import (  # noqa: E402
    LOCK_STALE_S, SKIP_FILE_NAME,
)

STATUS_FILE = HERE / "ring_status.json"
LOCK_DIR = HERE / ".sync.lock"
BATTERY_LOG = HERE / "battery_log.jsonl"
EVENTS_FILE = HERE / "events.jsonl"
CURSOR_FILE = HERE / "ring_cursor.txt"
SKIP_FILE = HERE / SKIP_FILE_NAME

# Full connect->drain cycles per sync run. Each failed cycle closes and
# reopens the dongle driver (a wedged serial/dongle state after extended
# idle persists across connect attempts within one driver session).
# Kept small so a down/unreachable ring fails the run in ~90 s instead of
# pinning the UI on "Syncing…" for many minutes — the scheduler retries
# every 15 min anyway.
CONNECT_CYCLES = 2
# Re-drain 1 h (in deciseconds) behind the saved cursor — decode dedupes,
# and the overlap absorbs small ring-clock adjustments after re-anchoring.
CURSOR_OVERLAP_DS = 36_000

# The pc-ble-driver H5 serial transport can wedge permanently (known
# upstream bug, blatann#75) — open() then fails with
# NRF_ERROR_SD_RPC_H5_TRANSPORT_STATE until the dongle is re-enumerated at
# the USB level. The RingDongleReset scheduled task (install once with
# ringlink/install_dongle_reset_task.sh) performs that replug-equivalent
# reset on demand, without elevation.
DONGLE_WEDGE_MARKERS = ("H5_TRANSPORT", "SD_RPC", "heard nothing")


def is_dongle_wedge(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}"
    return any(m in text for m in DONGLE_WEDGE_MARKERS)


def reset_dongle_usb() -> bool:
    """Request a USB-level dongle restart; True if a reset was arranged.

    Primary path: touch dongle_reset.request — the RingDongleReset scheduled
    task polls for it every 5 min (elevated) and runs the pnputil restart.
    A direct `schtasks /Run` is attempted first as a fast path, but tasks
    created from an elevated context are NOT controllable by non-elevated
    processes (Access is denied), so the flag file is the reliable path."""
    import subprocess
    if sys.platform != "win32":
        # The reset task (schtasks + pnputil) exists only on Windows; waiting
        # for it elsewhere just stalls the run for ~6 min.
        print("[sync] dongle USB reset is Windows-only; replug the dongle")
        return False
    flag = HERE / "dongle_reset.request"
    flag.touch()
    try:
        r = subprocess.run(["schtasks", "/Run", "/TN", "RingDongleReset"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            print("[sync] dongle USB reset triggered; waiting for re-enumeration")
            time.sleep(12)
            return True
    except Exception:
        pass
    print("[sync] dongle reset requested via flag file "
          "(RingDongleReset polls every 5 min); waiting")
    # Wait for the task to actually consume the flag (up to ~6 min), then
    # give the USB stack a moment to re-enumerate. Bailing after only 60 s
    # burned the daemon's reset budget before the reset ever fired.
    for _ in range(24):
        time.sleep(15)
        if not flag.exists():
            print("[sync] dongle reset executed; waiting for re-enumeration")
            time.sleep(15)
            return True
    print("[sync] dongle reset never picked up — is the RingDongleReset "
          "task installed? (install_dongle_reset_task.sh)")
    return False


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def read_status() -> dict:
    try:
        return json.loads(STATUS_FILE.read_text())
    except Exception:
        return {}


def write_status(state: str, **fields):
    prev = read_status()
    prev.update(fields)
    prev["state"] = state
    prev["updated_at"] = now_iso()
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(prev, indent=2))
    os.replace(tmp, STATUS_FILE)


def record_skip(reason: str, detail: str):
    """Say why this run did nothing, in its own file: the run that holds the
    lock owns ring_status.json, and a read-modify-write here could undo its
    last update. GET /api/ring/status returns this as `last_skip`."""
    print(detail)
    try:
        tmp = SKIP_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(
            {"reason": reason, "detail": detail, "at": now_iso()}, indent=2))
        os.replace(tmp, SKIP_FILE)
    except OSError as e:
        print(f"[sync] could not record the skip: {e}")


def read_skip() -> dict | None:
    try:
        return json.loads(SKIP_FILE.read_text())
    except Exception:
        return None


def clear_skip():
    try:
        SKIP_FILE.unlink()
    except FileNotFoundError:
        pass


def daemon_alive() -> bool:
    lock = HERE / ".daemon.lock"
    if not lock.exists():
        return False
    try:
        return pid_alive(int(lock.read_text().strip()))
    except Exception:
        return False


def read_cursor() -> int:
    try:
        return max(0, int(CURSOR_FILE.read_text().strip()))
    except Exception:
        return 0


def write_cursor(cursor: int):
    tmp = CURSOR_FILE.with_suffix(".tmp")
    tmp.write_text(str(int(cursor)) + "\n")
    os.replace(tmp, CURSOR_FILE)


def run_ring_session() -> int:
    """One BLE session: connect -> auth -> battery -> time-sync -> drain.

    Returns the number of event frames drained. Raises on any failure;
    the caller retries with a fresh driver."""
    from oura_ring import OuraRing, pick_port, load_key  # slow import (driver)

    ring = OuraRing(pick_port(None))
    ring.open()
    try:
        ring.connect(seconds=15, attempts=2)
        key = load_key()
        ring.authenticate(key)
        write_status("syncing", phase="connected", connected=True,
                     last_seen=now_iso())

        # Phone-faithful session order (open_ring §6.1/§10, btsnoop-verified):
        # subscribe+state_cmd+caps -> battery -> data_flush -> drain ->
        # ack-fetch (inside drain_events) -> time-sync LAST (elicits a fresh
        # 0x42 anchor that lands in the next drain).
        ring.engage_data_plane()

        b = ring.battery()
        level = b[0]
        with BATTERY_LOG.open("a") as f:
            f.write(json.dumps({"ts": int(time.time()), "level": level}) + "\n")
        write_status("syncing", phase="draining", battery=level)

        ring.data_flush()  # release flash-buffered events before GetEvent

        def on_batch(cursor: int):
            write_cursor(cursor)
            # Heartbeat: refresh updated_at every batch so the backend can
            # distinguish a long (legit) drain from a wedged/killed run.
            write_status("syncing", phase="draining", cursor=cursor)

        def drain(start_ds: int) -> int:
            count = 0
            with EVENTS_FILE.open("a") as f:
                for tag, payload, raw in ring.drain_events(start_ds,
                                                           on_batch=on_batch):
                    f.write(json.dumps({"ts": time.time(), "tag": tag,
                                        "raw": raw.hex()}) + "\n")
                    count += 1
            return count

        # Incremental drain from the saved cursor (minus overlap) — keeps the
        # BLE session short as history grows (long full drains were dropping
        # the link mid-drain with connection_timeout).
        saved = read_cursor()
        start_ds = max(0, saved - CURSOR_OVERLAP_DS)
        n = drain(start_ds)
        if n == 0 and start_ds > 0:
            # A ring reboot / clock regression can leave the saved cursor
            # beyond ring time -> empty drains forever. Full drain once;
            # decode-side dedupe makes this safe.
            print("incremental drain empty; falling back to full drain")
            write_cursor(0)
            n = drain(0)
        print(f"{n} event frame(s) drained")
        ring.sync_time()  # keep ring clock anchored (enables 0x42 anchors)
        return n
    finally:
        try:
            ring.close()
        except Exception:
            pass


# The lock this run holds, as (inode, mtime in ns). A lock directory is
# never written to, so the pair names one lock: a lock taken again after it
# was removed has a new mtime even if the inode number is reused.
_held: tuple[int, int] | None = None


def _lock_id() -> tuple[int, int] | None:
    """(inode, mtime ns) of the lock directory, or None when there is none."""
    try:
        st = LOCK_DIR.stat()
    except FileNotFoundError:
        return None
    return st.st_ino, st.st_mtime_ns


def _remove_lock_if(expected: tuple[int, int]) -> None:
    """Remove the lock only if it is still the one identified by `expected`.

    A check followed by rmdir could remove a lock another run took in
    between. Instead the lock is first moved aside with one atomic rename,
    and the moved directory is compared: if it is a different lock, it goes
    back. Only a third run taking the lock in the instant it is moved aside
    can still get past this."""
    aside = LOCK_DIR.with_name(
        f"{LOCK_DIR.name}.stale-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    try:
        LOCK_DIR.rename(aside)
    except FileNotFoundError:
        return  # already gone
    try:
        st = aside.stat()
        moved = (st.st_ino, st.st_mtime_ns)
    except FileNotFoundError:
        return
    if moved == expected:
        aside.rmdir()
        return
    try:
        aside.rename(LOCK_DIR)  # another run's lock: put it back
    except OSError:
        aside.rmdir()  # a third run holds the lock now; theirs stays


def take_lock() -> bool:
    """Take the one-shot sync lock. False (with the skip recorded) when
    another run holds it. A stale lock (LOCK_STALE_S, the same limit the
    backend uses) is broken. The lock can vanish or be retaken by another
    run between any two of these steps; neither may crash the run or
    remove the other run's lock."""
    global _held
    try:
        LOCK_DIR.mkdir()
        _held = _lock_id()
        return True
    except FileExistsError:
        pass
    found = _lock_id()
    if found is not None:  # None = released since our mkdir
        age = time.time() - found[1] / 1e9
        if age < LOCK_STALE_S:
            record_skip("busy", "another sync is running "
                        f"(lock taken {int(age)} s ago), skipping")
            return False
        _remove_lock_if(found)  # stale: break exactly that lock
    try:
        LOCK_DIR.mkdir()
        _held = _lock_id()
        return True
    except FileExistsError:
        record_skip("busy", "another sync took the lock first, skipping")
        return False


def release_lock() -> None:
    """Remove this run's lock, but not one another run took after ours was
    broken as stale."""
    global _held
    if _held is not None:
        _remove_lock_if(_held)
        _held = None


def main():
    # The persistent daemon (ring_daemon.py) owns the dongle while alive —
    # a one-shot sync would fight it over the serial port and the link.
    if daemon_alive():
        print("ring daemon is running — one-shot sync skipped")
        return 0
    if not take_lock():
        return 0
    clear_skip()  # a skip reported before this run is no longer news

    try:
        import decode_events

        n = None
        last_exc = None
        cycle = 0
        max_cycles = CONNECT_CYCLES
        dongle_reset_done = False
        while cycle < max_cycles:
            cycle += 1
            write_status("syncing", phase="connecting", attempt=cycle,
                         last_error=None)
            try:
                n = run_ring_session()
                break
            except Exception as e:
                last_exc = e
                traceback.print_exc()
                if is_dongle_wedge(e) and not dongle_reset_done:
                    # Dongle serial transport is dead — plain reopen won't
                    # help. USB-restart it (replug equivalent), then retry
                    # (grants one extra cycle even if this was the last).
                    write_status("syncing", phase="dongle_reset", attempt=cycle,
                                 last_error=f"{type(e).__name__}: {e}")
                    dongle_reset_done = True
                    if reset_dongle_usb():
                        max_cycles = max(max_cycles, cycle + 1)
                        continue
                    raise RuntimeError(
                        "dongle transport wedged — unplug/replug the nRF "
                        "dongle, or run ringlink/install_dongle_reset_task.sh "
                        "once (admin) to enable automatic recovery") from e
                if cycle < max_cycles:
                    delay = 8
                    print(f"[sync] cycle {cycle}/{max_cycles} failed "
                          f"({type(e).__name__}: {e}); reopening driver in {delay}s")
                    write_status("syncing", phase="retry_wait", attempt=cycle,
                                 last_error=f"{type(e).__name__}: {e}")
                    time.sleep(delay)
        if n is None:
            raise last_exc

        write_status("syncing", phase="ingesting", frames_drained=n)
        decode_events.cmd_decode(EVENTS_FILE, decode_events.DECODED_FILE)
        decode_events.cmd_export(EVENTS_FILE, min_temp_c=20.0)
        decode_events.cmd_ingest()

        write_status("idle", phase=None, connected=False,
                     last_sync_ok=True, last_sync_time=now_iso(),
                     last_frames=n)
        print("sync complete")
        return 0
    except SystemExit as e:
        write_status("idle", phase=None, connected=False, last_sync_ok=False,
                     last_error=str(e))
        raise
    except Exception as e:
        traceback.print_exc()
        write_status("idle", phase=None, connected=False, last_sync_ok=False,
                     last_error=f"{type(e).__name__}: {e}")
        return 1
    finally:
        try:
            release_lock()
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
