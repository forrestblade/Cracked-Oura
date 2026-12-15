"""backend/src/api/ring.py: the indicator the header shows, and the sync.log
a manual 'Sync now' writes to."""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from backend.src.api import ring
from backend.src.sync_lock import release, try_lock


@pytest.fixture
def rl(tmp_path, monkeypatch):
    d = tmp_path / "ringlink"
    d.mkdir()
    monkeypatch.setattr(ring, "RINGLINK", d)
    monkeypatch.setattr(ring, "STATUS_FILE", d / "ring_status.json")
    monkeypatch.setattr(ring, "LOCK_FILE", d / ".sync.flock")
    monkeypatch.setattr(ring, "SYNC_SCRIPT", d / "sync_ring.py")
    monkeypatch.setattr(ring, "RINGLINK_VENV", d / "venv310")
    monkeypatch.setenv("RINGLINK_PYTHON", sys.executable)
    return d


def ago(**kw) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def status(rl, **st):
    (rl / "ring_status.json").write_text(json.dumps(st))


_held: list[int] = []


@pytest.fixture(autouse=True)
def _release_locks():
    yield
    while _held:
        release(_held.pop())


def lock(rl):
    """A running sync holds the lock (released after the test)."""
    fd = try_lock(rl / ".sync.flock")
    assert fd is not None
    _held.append(fd)


def daemon(rl):
    (rl / ".daemon.lock").write_text(f"{os.getpid()}\n")


def test_no_status_file_is_an_error(rl):
    r = ring.ring_status()
    assert r["indicator"] == "error"
    assert r["syncing"] is False and r["live"] is False


def test_recent_good_sync_is_ok(rl):
    status(rl, state="idle", last_sync_ok=True, last_sync_time=ago(minutes=5),
           updated_at=ago(minutes=5), battery=71)
    r = ring.ring_status()
    assert r["indicator"] == "ok" and r["battery"] == 71


def test_old_good_sync_is_stale(rl):
    status(rl, state="idle", last_sync_ok=True, last_sync_time=ago(hours=2),
           updated_at=ago(hours=2))
    assert ring.ring_status()["indicator"] == "stale"


def test_failed_sync_shows_its_error(rl):
    status(rl, state="idle", last_sync_ok=False, last_error="TimeoutError: x",
           updated_at=ago(minutes=1))
    r = ring.ring_status()
    assert r["indicator"] == "error" and r["last_error"] == "TimeoutError: x"


def test_running_sync_with_heartbeat_is_syncing(rl):
    status(rl, state="syncing", phase="draining", updated_at=ago(seconds=10))
    lock(rl)
    r = ring.ring_status()
    assert r["indicator"] == "syncing" and r["syncing"] is True


def test_running_sync_without_heartbeat_is_wedged(rl):
    status(rl, state="syncing", phase="draining", updated_at=ago(minutes=10))
    lock(rl)
    r = ring.ring_status()
    assert r["indicator"] == "error"
    assert "no heartbeat" in r["last_error"]


def test_syncing_state_without_lock_is_a_killed_run(rl):
    """A sync killed hard leaves state=syncing behind but no lock: not
    syncing, and an error that says the run never finished, even when the
    run before it was fine."""
    status(rl, state="syncing", phase="draining", updated_at=ago(seconds=5),
           last_sync_ok=True, last_sync_time=ago(minutes=3))
    r = ring.ring_status()
    assert r["syncing"] is False and r["indicator"] == "error"
    assert r["last_error"] == (
        "the last sync stopped without finishing (killed or crashed)"
        " in phase draining")


def test_run_that_finishes_during_the_lock_look_is_not_killed(rl, monkeypatch):
    """The run writes idle before it lets go of the lock; a status read just
    before that and a lock look just after must not call it killed."""
    status(rl, state="syncing", phase="ingesting", updated_at=ago(seconds=1))

    def finished_meanwhile(path):
        status(rl, state="idle", last_sync_ok=True, last_sync_time=ago(seconds=0),
               updated_at=ago(seconds=0))
        return False

    monkeypatch.setattr(ring, "lock_held", finished_meanwhile)
    r = ring.ring_status()
    assert r["indicator"] == "ok" and r["last_error"] is None


def test_live_daemon_connected_is_ok(rl):
    daemon(rl)
    status(rl, state="live", phase="live", connected=True, updated_at=ago(seconds=5))
    r = ring.ring_status()
    assert r["indicator"] == "ok" and r["live"] is True


@pytest.mark.parametrize("phase", ["connecting", "retry_wait", "reconnect_wait",
                                   "dongle_reset"])
def test_live_daemon_between_connections_is_waiting(rl, phase):
    daemon(rl)
    status(rl, state="live", phase=phase, updated_at=ago(seconds=5))
    r = ring.ring_status()
    assert r["indicator"] == "waiting" and r["waiting"] is True
    assert r["syncing"] is False


def test_live_daemon_without_heartbeat_is_wedged(rl):
    daemon(rl)
    status(rl, state="live", phase="live", updated_at=ago(minutes=30))
    assert ring.ring_status()["indicator"] == "error"


def test_live_state_with_dead_daemon_falls_back_to_last_sync(rl):
    (rl / ".daemon.lock").write_text("999999999\n")
    status(rl, state="live", phase="live", updated_at=ago(seconds=5),
           last_sync_ok=True, last_sync_time=ago(minutes=2))
    r = ring.ring_status()
    assert r["live"] is False and r["indicator"] == "ok"


def test_bad_timestamps_do_not_break_the_endpoint(rl):
    status(rl, state="idle", last_sync_ok=True, last_sync_time="yesterday",
           updated_at="soon")
    assert ring.ring_status()["indicator"] == "stale"


# --- Sync now ----------------------------------------------------------------

def test_fresh_sync_lock_is_409(rl):
    (rl / "sync_ring.py").write_text("")
    lock(rl)
    with pytest.raises(HTTPException) as e:
        ring.ring_sync()
    assert e.value.status_code == 409


def test_lock_file_nobody_holds_allows_a_new_sync(rl, monkeypatch):
    """A finished or killed run leaves the file but not the lock."""
    (rl / "sync_ring.py").write_text("")
    lock(rl)
    release(_held.pop())
    assert (rl / ".sync.flock").exists()
    spawned = []
    monkeypatch.setattr(ring.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    assert ring.ring_sync() == {"message": "sync started"}
    assert len(spawned) == 1


def test_spawn_failure_is_500(rl, monkeypatch):
    (rl / "sync_ring.py").write_text("")

    def boom(*a, **k):
        raise OSError("exec format error")

    monkeypatch.setattr(ring.subprocess, "Popen", boom)
    with pytest.raises(HTTPException) as e:
        ring.ring_sync()
    assert e.value.status_code == 500 and "exec format error" in e.value.detail


def test_sync_output_and_errors_land_in_sync_log(rl):
    """Real child process: stdout and stderr both append to sync.log."""
    (rl / "sync.log").write_text("earlier run\n")
    (rl / "sync_ring.py").write_text(
        "import sys\n"
        "print('[sync] cycle 1/2 failed')\n"
        "sys.stderr.write('Traceback: RuntimeError: SD_RPC\\n')\n"
        "sys.exit(1)\n")
    assert ring.ring_sync() == {"message": "sync started"}
    log = rl / "sync.log"
    deadline = time.time() + 20
    while "SD_RPC" not in log.read_text() and time.time() < deadline:
        time.sleep(0.1)
    text = log.read_text()
    assert text.startswith("earlier run\n")
    assert "[sync] cycle 1/2 failed" in text
    assert "Traceback: RuntimeError: SD_RPC" in text


# --- a lock file the backend cannot open ---------------------------------------

unwritable = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user")


def read_only_lock(rl):
    f = rl / ".sync.flock"
    f.write_text("")
    f.chmod(0o400)
    return f


@unwritable
def test_unopenable_lock_file_is_reported_not_a_500(rl):
    f = read_only_lock(rl)
    status(rl, state="idle", last_sync_ok=True, last_sync_time=ago(minutes=5),
           updated_at=ago(minutes=5))
    r = ring.ring_status()
    assert r["indicator"] == "error" and r["syncing"] is False
    assert r["last_error"].startswith(f"cannot open the sync lock {f}")
    assert "Permission denied" in r["last_error"]


@unwritable
def test_sync_now_with_unopenable_lock_file_says_why(rl, monkeypatch):
    f = read_only_lock(rl)
    (rl / "sync_ring.py").write_text("")
    spawned = []
    monkeypatch.setattr(ring.subprocess, "Popen", lambda *a, **k: spawned.append(a))
    with pytest.raises(HTTPException) as e:
        ring.ring_sync()
    assert e.value.status_code == 503
    assert str(f) in e.value.detail and spawned == []


# --- what the header reads from the status --------------------------------------

def test_status_fields_reach_the_header(rl):
    status(rl, state="syncing", phase="retry_wait", attempt=2, battery=64,
           last_seen=ago(minutes=3), last_sync_ok=True,
           last_sync_time="2026-12-15T06:00:00+00:00", last_frames=41,
           updated_at=ago(seconds=5))
    lock(rl)
    r = ring.ring_status()
    assert r["indicator"] == "syncing"
    st = json.loads((rl / "ring_status.json").read_text())
    for key in ("phase", "attempt", "battery", "last_seen", "last_sync_ok",
                "last_sync_time", "last_frames", "updated_at"):
        assert r[key] == st[key], key


def test_live_daemon_ingesting_is_still_connected(rl):
    daemon(rl)
    status(rl, state="live", phase="ingesting", connected=True,
           updated_at=ago(seconds=5))
    r = ring.ring_status()
    assert r["indicator"] == "ok" and r["live"] is True
    assert r["syncing"] is False


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user")
def test_live_daemon_does_not_need_the_sync_lock(rl):
    """The daemon never takes the one-shot lock, so a lock file nobody can
    open is no error while it holds the link."""
    f = rl / ".sync.flock"
    f.write_text("")
    f.chmod(0o400)
    daemon(rl)
    status(rl, state="live", phase="live", connected=True,
           updated_at=ago(seconds=5))
    r = ring.ring_status()
    assert r["indicator"] == "ok" and r["last_error"] is None


def test_without_the_sync_script_ring_is_unavailable(rl):
    assert not (rl / "sync_ring.py").exists()
    assert ring.ring_status()["available"] is False
    with pytest.raises(HTTPException) as e:
        ring.ring_sync()
    assert e.value.status_code == 503


@pytest.mark.parametrize("connected, message", [
    (True, "Ring is live — already syncing automatically."),
    (False, "Ring is napping — dock it ~5 s to sync now."),
])
def test_sync_now_with_the_daemon_running_says_what_it_does(
        rl, monkeypatch, connected, message):
    (rl / "sync_ring.py").write_text("")
    daemon(rl)
    status(rl, state="live", connected=connected, updated_at=ago(seconds=5))
    monkeypatch.setattr(ring.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("spawned a sync"))
    assert ring.ring_sync() == {"message": message}
