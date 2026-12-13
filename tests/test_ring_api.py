"""backend/src/api/ring.py: 'Sync now' picks the interpreter per OS."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from backend.src.api import ring
from backend.src.sync_lock import release, try_lock


@pytest.fixture
def ringlink(tmp_path, monkeypatch):
    rl = tmp_path / "ringlink"
    rl.mkdir()
    (rl / "sync_ring.py").write_text("")
    monkeypatch.setattr(ring, "RINGLINK", rl)
    monkeypatch.setattr(ring, "STATUS_FILE", rl / "ring_status.json")
    monkeypatch.setattr(ring, "LOCK_FILE", rl / ".sync.flock")
    monkeypatch.setattr(ring, "SYNC_SCRIPT", rl / "sync_ring.py")
    monkeypatch.setattr(ring, "RINGLINK_VENV", rl / "venv310")
    monkeypatch.setattr(ring, "SKIP_FILE", rl / "sync_skip.json", raising=False)
    monkeypatch.delenv("RINGLINK_PYTHON", raising=False)
    calls = []

    class FakePopen:
        def __init__(self, args, **kw):
            calls.append((args, kw))

    monkeypatch.setattr(ring.subprocess, "Popen", FakePopen)
    return rl, calls


def native_venv_python(venv: Path) -> Path:
    if sys.platform == "win32":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


@pytest.fixture
def ring_venv(ringlink):
    """A ring set up for sync: ringlink/venv310 has its python."""
    rl, _ = ringlink
    exe = native_venv_python(rl / "venv310")
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    return exe


def test_sync_uses_native_venv_python(ringlink):
    rl, calls = ringlink
    exe = native_venv_python(rl / "venv310")
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    assert ring.ring_sync() == {"message": "sync started"}
    (args, kw), = calls
    assert args == [str(exe), "-u", str(rl / "sync_ring.py")]
    assert kw["cwd"] == str(rl)
    assert ring.ring_status()["available"] is True


def test_sync_env_override(ringlink, monkeypatch, tmp_path):
    rl, calls = ringlink
    exe = tmp_path / "custom" / "python3"
    exe.parent.mkdir()
    exe.write_text("")
    monkeypatch.setenv("RINGLINK_PYTHON", str(exe))
    ring.ring_sync()
    assert calls[0][0][0] == str(exe)


def test_sync_env_override_missing_is_unavailable(ringlink, monkeypatch, tmp_path):
    rl, calls = ringlink
    monkeypatch.setenv("RINGLINK_PYTHON", str(tmp_path / "missing" / "python"))
    assert ring.ring_status()["available"] is False
    with pytest.raises(HTTPException) as e:
        ring.ring_sync()
    assert e.value.status_code == 503
    assert calls == []


def test_without_venv_or_override_ring_is_unavailable(ringlink, monkeypatch):
    # No ring set up (no venv310, no RINGLINK_PYTHON): the backend's own
    # python has no BLE driver, so no indicator and no Sync button.
    rl, calls = ringlink
    monkeypatch.delenv("RINGLINK_PYTHON", raising=False)
    assert ring.ringlink_python() is None
    assert ring.ring_status()["available"] is False
    with pytest.raises(HTTPException) as e:
        ring.ring_sync()
    assert e.value.status_code == 503
    assert calls == []


def test_sync_frozen_without_venv_is_unavailable(ringlink, monkeypatch):
    rl, calls = ringlink
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert ring.ring_status()["available"] is False
    with pytest.raises(HTTPException):
        ring.ring_sync()
    assert calls == []


def test_daemon_lock_with_live_pid_short_circuits(ringlink, ring_venv):
    rl, calls = ringlink
    (rl / ".daemon.lock").write_text(f"{os.getpid()}\n")
    msg = ring.ring_sync()["message"]
    assert "dock it" in msg or "live" in msg
    assert calls == []


def test_daemon_lock_with_dead_pid_is_ignored(ringlink, ring_venv):
    rl, calls = ringlink
    (rl / ".daemon.lock").write_text("999999999\n")
    assert ring.ring_sync() == {"message": "sync started"}


# --- the sync lock: backend and sync_ring.py must agree --------------------

@pytest.fixture
def sync_ring_in(ringlink, monkeypatch):
    """sync_ring.py pointed at the same tmp ringlink folder as the backend."""
    import sync_ring
    rl, _ = ringlink
    monkeypatch.setattr(sync_ring, "HERE", rl)
    monkeypatch.setattr(sync_ring, "STATUS_FILE", rl / "ring_status.json")
    monkeypatch.setattr(sync_ring, "LOCK_FILE", rl / ".sync.flock")
    monkeypatch.setattr(sync_ring, "SKIP_FILE", rl / "sync_skip.json",
                        raising=False)
    runs = []
    monkeypatch.setattr(sync_ring, "run_ring_session",
                        lambda: runs.append(1) or 0)
    import decode_events
    for step in ("cmd_decode", "cmd_export", "cmd_ingest"):
        monkeypatch.setattr(decode_events, step, lambda *a, **k: None)
    return sync_ring, runs


def test_backend_and_sync_ring_use_one_lock_file(sync_ring_in):
    import sync_ring
    assert ring.LOCK_FILE == sync_ring.LOCK_FILE


def test_backend_look_at_the_lock_does_not_make_a_run_skip(
        ringlink, ring_venv, sync_ring_in, monkeypatch):
    """GET /api/ring/status takes the lock for an instant to see whether it
    is held. A run starting in that instant waits instead of skipping."""
    sync_ring, runs = sync_ring_in
    looks = []
    real_try = sync_ring.try_lock

    def status_poll_in_between(path):
        if not looks:  # the backend holds it at the run's first try
            looks.append(try_lock(path))
            return real_try(path)  # busy
        release(looks[0])
        return real_try(path)

    monkeypatch.setattr(sync_ring, "try_lock", status_poll_in_between)
    monkeypatch.setattr(sync_ring.time, "sleep", lambda s: None)
    assert sync_ring.main() == 0
    assert runs == [1]
    assert ring.ring_status()["last_skip"] is None


def test_sync_while_locked_reports_busy_not_nothing(ringlink, ring_venv,
                                                   sync_ring_in, monkeypatch):
    """A second sync while one holds the lock: "Sync now" gets a 409 that
    says so, and a run started anyway (scheduler, or a race with the
    button) leaves reason "busy" in GET /api/ring/status."""
    rl, calls = ringlink
    sync_ring, runs = sync_ring_in
    assert ring.ring_status()["last_skip"] is None
    monkeypatch.setattr(sync_ring.time, "sleep", lambda s: None)
    holder = try_lock(rl / ".sync.flock")  # another run holds it
    assert holder is not None

    with pytest.raises(HTTPException) as e:
        ring.ring_sync()
    assert e.value.status_code == 409
    assert "already running" in e.value.detail
    assert calls == []

    assert sync_ring.main() == 0
    assert runs == []
    skip = ring.ring_status()["last_skip"]
    assert skip["reason"] == "busy"
    assert "another sync is running" in skip["detail"]
    assert ring.lock_held(rl / ".sync.flock")  # the holder keeps its lock

    # Once the holder is done, the next run clears the old skip.
    release(holder)
    assert sync_ring.main() == 0
    assert runs == [1]
    assert ring.ring_status()["last_skip"] is None
