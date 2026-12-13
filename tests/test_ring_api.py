"""backend/src/api/ring.py: 'Sync now' picks the interpreter per OS."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from backend.src.api import ring


@pytest.fixture
def ringlink(tmp_path, monkeypatch):
    rl = tmp_path / "ringlink"
    rl.mkdir()
    (rl / "sync_ring.py").write_text("")
    monkeypatch.setattr(ring, "RINGLINK", rl)
    monkeypatch.setattr(ring, "STATUS_FILE", rl / "ring_status.json")
    monkeypatch.setattr(ring, "LOCK_DIR", rl / ".sync.lock")
    monkeypatch.setattr(ring, "SYNC_SCRIPT", rl / "sync_ring.py")
    monkeypatch.setattr(ring, "RINGLINK_VENV", rl / "venv310")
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


def test_sync_without_venv_uses_running_python(ringlink):
    rl, calls = ringlink
    ring.ring_sync()
    assert calls[0][0][0] == sys.executable


def test_sync_frozen_without_venv_is_unavailable(ringlink, monkeypatch):
    rl, calls = ringlink
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert ring.ring_status()["available"] is False
    with pytest.raises(HTTPException):
        ring.ring_sync()
    assert calls == []


def test_daemon_lock_with_live_pid_short_circuits(ringlink):
    rl, calls = ringlink
    (rl / ".daemon.lock").write_text(f"{os.getpid()}\n")
    msg = ring.ring_sync()["message"]
    assert "dock it" in msg or "live" in msg
    assert calls == []


def test_daemon_lock_with_dead_pid_is_ignored(ringlink):
    rl, calls = ringlink
    (rl / ".daemon.lock").write_text("999999999\n")
    assert ring.ring_sync() == {"message": "sync started"}
