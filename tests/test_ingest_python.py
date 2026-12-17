"""decode_events ingest and sync_ring pick interpreters/pids on any OS."""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

import decode_events as de
import sync_ring
from test_export_csv import exported  # noqa: F401  (fixture)


@pytest.fixture
def no_override(monkeypatch, tmp_path):
    monkeypatch.delenv("CRACKED_OURA_PYTHON", raising=False)
    monkeypatch.setattr(de, "BACKEND_VENV", tmp_path / "backend-venv")
    return tmp_path / "backend-venv"


def test_backend_python_prefers_env(no_override, monkeypatch):
    monkeypatch.setenv("CRACKED_OURA_PYTHON", "/opt/py/bin/python3")
    assert de.backend_python() == Path("/opt/py/bin/python3")


def test_backend_python_native_venv(no_override):
    sub = ("Scripts", "python.exe") if sys.platform == "win32" else ("bin", "python")
    exe = no_override.joinpath(*sub)
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    assert de.backend_python() == exe


def test_backend_python_does_not_fall_back_to_running(no_override):
    assert de.backend_python() is None


def test_ingest_without_backend_python_exits_clearly(no_override, monkeypatch):
    ran = []
    monkeypatch.setattr(de.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(SystemExit) as e:
        de.cmd_ingest()
    msg = str(e.value)
    assert "backend python not found" in msg
    assert "CRACKED_OURA_PYTHON" in msg and str(no_override) in msg
    sub = ("Scripts", "python.exe") if sys.platform == "win32" else ("bin", "python")
    assert str(no_override.joinpath(*sub)) in msg
    assert "None" not in msg
    assert ran == []


def test_ingest_missing_override_exits(no_override, monkeypatch, tmp_path):
    monkeypatch.setenv("CRACKED_OURA_PYTHON", str(tmp_path / "nope" / "python"))
    with pytest.raises(SystemExit) as e:
        de.cmd_ingest()
    assert "CRACKED_OURA_PYTHON" in str(e.value)
    assert str(tmp_path / "nope" / "python") in str(e.value)


def test_ingest_runs_resolved_python_end_to_end(exported, no_override,  # noqa: F811
                                                monkeypatch, tmp_path, capsys):
    """Real subprocess: the interpreter named by CRACKED_OURA_PYTHON (here
    the test's own) ingests the export into a database in a temp folder."""
    monkeypatch.setenv("CRACKED_OURA_PYTHON", sys.executable)
    data = tmp_path / "data"
    monkeypatch.setenv("CRACKED_OURA_DATA_DIR", str(data))
    de.cmd_ingest()
    assert "ingested into" in capsys.readouterr().out
    dbs = list(data.glob("*.db"))
    assert len(dbs) == 1
    with sqlite3.connect(dbs[0]) as con:
        tables = [r[0] for r in con.execute(
            "select name from sqlite_master where type='table'")]
        counts = {t: con.execute(f'select count(*) from "{t}"').fetchone()[0]
                  for t in tables}
    assert sum(counts.values()) > 0


def test_sync_ring_pid_alive_is_cross_platform():
    assert sync_ring.pid_alive(os.getpid()) is True
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert sync_ring.pid_alive(p.pid) is False


def test_sync_ring_daemon_alive_reads_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(sync_ring, "HERE", tmp_path)
    assert sync_ring.daemon_alive() is False
    (tmp_path / ".daemon.lock").write_text(f"{os.getpid()}\n")
    assert sync_ring.daemon_alive() is True


def test_dongle_reset_returns_at_once_off_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(sync_ring, "HERE", tmp_path)
    monkeypatch.setattr(sync_ring.sys, "platform", "darwin")
    slept = []
    monkeypatch.setattr(sync_ring.time, "sleep", slept.append)
    assert sync_ring.reset_dongle_usb() is False
    assert slept == []
    assert not (tmp_path / "dongle_reset.request").exists()


def test_stuck_ingest_child_is_killed_at_the_timeout(no_override, monkeypatch,
                                                     tmp_path, capsys):
    """Real subprocess that hangs: cmd_ingest gives up after INGEST_TIMEOUT_S,
    the child is gone afterwards and the exit message says what happened."""
    monkeypatch.setenv("CRACKED_OURA_PYTHON", sys.executable)
    zip_path = tmp_path / "export.zip"
    zip_path.write_bytes(b"")
    monkeypatch.setattr(de, "EXPORT_ZIP", zip_path)
    monkeypatch.setattr(de, "INGEST_SNIPPET", (
        "import os, sys, time\n"
        "print('child pid', os.getpid(), flush=True)\n"
        "time.sleep(8)\n"
        "print('child finished', flush=True)\n"))
    monkeypatch.setattr(de, "INGEST_TIMEOUT_S", 1)
    t0 = time.monotonic()
    with pytest.raises(SystemExit) as e:
        de.cmd_ingest()
    assert time.monotonic() - t0 < 6
    assert str(e.value) == ("ingest stopped after 1 s without finishing; "
                            "the next run ingests again")
    out = capsys.readouterr().out
    assert "child finished" not in out
    if sys.platform != "win32":
        # What the child printed before it was killed is passed on.
        pid = int(out.split("child pid", 1)[1].split()[0])
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_ingest_timeout_argument_overrides_the_default(no_override, monkeypatch,
                                                       tmp_path):
    monkeypatch.setenv("CRACKED_OURA_PYTHON", sys.executable)
    zip_path = tmp_path / "export.zip"
    zip_path.write_bytes(b"")
    monkeypatch.setattr(de, "EXPORT_ZIP", zip_path)
    seen = []

    def fake_run(*a, **k):
        seen.append(k.get("timeout"))
        return subprocess.CompletedProcess(a[0], 0, "", "")

    monkeypatch.setattr(de.subprocess, "run", fake_run)
    de.cmd_ingest()
    de.cmd_ingest(timeout=42.5)
    assert seen == [de.INGEST_TIMEOUT_S, 42.5]
