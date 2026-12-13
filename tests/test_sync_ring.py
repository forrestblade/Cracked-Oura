"""sync_ring: status file, cursor, lock handling and how a run reports
success and failure. The BLE session is replaced by a stub, so no ring,
dongle or key is needed."""
from __future__ import annotations

import os
import time

import pytest

import decode_events
import sync_ring


@pytest.fixture
def sr(tmp_path, monkeypatch):
    """sync_ring with every file it writes redirected to tmp_path, sleeps
    recorded instead of slept, and the decode/export/ingest steps stubbed."""
    monkeypatch.setattr(sync_ring, "HERE", tmp_path)
    monkeypatch.setattr(sync_ring, "STATUS_FILE", tmp_path / "ring_status.json")
    monkeypatch.setattr(sync_ring, "LOCK_DIR", tmp_path / ".sync.lock")
    monkeypatch.setattr(sync_ring, "BATTERY_LOG", tmp_path / "battery_log.jsonl")
    monkeypatch.setattr(sync_ring, "EVENTS_FILE", tmp_path / "events.jsonl")
    monkeypatch.setattr(sync_ring, "CURSOR_FILE", tmp_path / "ring_cursor.txt")
    monkeypatch.setattr(sync_ring, "SKIP_FILE", tmp_path / "sync_skip.json",
                        raising=False)
    sleeps = []
    monkeypatch.setattr(sync_ring.time, "sleep", sleeps.append)
    steps = []
    monkeypatch.setattr(decode_events, "cmd_decode", lambda *a, **k: steps.append("decode"))
    monkeypatch.setattr(decode_events, "cmd_export", lambda *a, **k: steps.append("export"))
    monkeypatch.setattr(decode_events, "cmd_ingest", lambda *a, **k: steps.append("ingest"))
    # exposed as sr.sleeps / sr.steps; monkeypatch removes them afterwards
    monkeypatch.setattr(sync_ring, "sleeps", sleeps, raising=False)
    monkeypatch.setattr(sync_ring, "steps", steps, raising=False)
    return sync_ring


def session_results(monkeypatch, *results):
    """Make run_ring_session return or raise each item in turn."""
    calls = []
    it = iter(results)

    def fake():
        calls.append(1)
        r = next(it)
        if isinstance(r, BaseException):
            raise r
        return r

    monkeypatch.setattr(sync_ring, "run_ring_session", fake)
    return calls


# --- status file -------------------------------------------------------------

def test_write_status_merges_and_stamps(sr):
    sr.write_status("syncing", phase="connecting", attempt=1)
    sr.write_status("syncing", phase="draining", battery=80)
    st = sr.read_status()
    assert st["state"] == "syncing"
    assert st["phase"] == "draining"
    assert st["attempt"] == 1 and st["battery"] == 80
    assert st["updated_at"].endswith("+00:00")
    assert not sr.STATUS_FILE.with_suffix(".tmp").exists()


@pytest.mark.parametrize("content", [None, "", "{not json"])
def test_read_status_tolerates_missing_or_corrupt_file(sr, content):
    if content is not None:
        sr.STATUS_FILE.write_text(content)
    assert sr.read_status() == {}


def test_write_status_recovers_from_corrupt_file(sr):
    sr.STATUS_FILE.write_text("{half")
    sr.write_status("idle", last_sync_ok=True)
    assert sr.read_status()["last_sync_ok"] is True


# --- cursor ------------------------------------------------------------------

@pytest.mark.parametrize("content, expected", [
    (None, 0), ("", 0), ("abc", 0), ("-5\n", 0), ("123456\n", 123456),
])
def test_read_cursor(sr, content, expected):
    if content is not None:
        sr.CURSOR_FILE.write_text(content)
    assert sr.read_cursor() == expected


def test_write_cursor_round_trips(sr):
    sr.write_cursor(42.9)
    assert sr.CURSOR_FILE.read_text() == "42\n"
    assert sr.read_cursor() == 42


# --- dongle wedge detection --------------------------------------------------

@pytest.mark.parametrize("exc, wedge", [
    (RuntimeError("NRF_ERROR_SD_RPC_H5_TRANSPORT_STATE"), True),
    (RuntimeError("open failed: heard nothing from dongle"), True),
    (TimeoutError("connection_timeout"), False),
])
def test_is_dongle_wedge(exc, wedge):
    assert sync_ring.is_dongle_wedge(exc) is wedge


# --- main(): one full run ----------------------------------------------------

def test_successful_run_reports_ok_and_releases_lock(sr, monkeypatch, capsys):
    session_results(monkeypatch, 17)
    assert sr.main() == 0
    st = sr.read_status()
    assert st["state"] == "idle" and st["last_sync_ok"] is True
    assert st["last_frames"] == 17 and st["connected"] is False
    assert st["last_sync_time"]
    assert sr.steps == ["decode", "export", "ingest"]
    assert not sr.LOCK_DIR.exists()
    assert "sync complete" in capsys.readouterr().out


def test_failed_cycles_retry_then_report_the_error(sr, monkeypatch, capsys):
    calls = session_results(monkeypatch, TimeoutError("scan found nothing"),
                            TimeoutError("scan found nothing"))
    assert sr.main() == 1
    assert len(calls) == sr.CONNECT_CYCLES
    st = sr.read_status()
    assert st["state"] == "idle" and st["last_sync_ok"] is False
    assert st["last_error"] == "TimeoutError: scan found nothing"
    assert sr.steps == []
    assert sr.sleeps == [8] * (sr.CONNECT_CYCLES - 1)
    assert not sr.LOCK_DIR.exists()
    out = capsys.readouterr()
    # stdout and stderr both go to sync.log (ring.py redirects both)
    assert "reopening driver" in out.out
    assert "Traceback" in out.err and "scan found nothing" in out.err


def test_second_cycle_success_after_a_failure(sr, monkeypatch):
    session_results(monkeypatch, OSError("link dropped"), 3)
    assert sr.main() == 0
    st = sr.read_status()
    assert st["last_sync_ok"] is True and st["last_error"] is None


def test_wedged_dongle_off_windows_says_how_to_recover(sr, monkeypatch):
    monkeypatch.setattr(sr.sys, "platform", "linux")
    calls = session_results(monkeypatch, RuntimeError("SD_RPC open failed"))
    assert sr.main() == 1
    assert len(calls) == 1  # no pointless second cycle on a dead transport
    assert "unplug/replug" in sr.read_status()["last_error"]


def test_wedged_dongle_reset_grants_one_more_cycle(sr, monkeypatch):
    monkeypatch.setattr(sr, "reset_dongle_usb", lambda: True)
    monkeypatch.setattr(sr, "CONNECT_CYCLES", 1)
    calls = session_results(monkeypatch, RuntimeError("H5_TRANSPORT"), 5)
    assert sr.main() == 0
    assert len(calls) == 2


def test_ingest_exit_is_recorded_and_reraised(sr, monkeypatch):
    session_results(monkeypatch, 1)

    def boom():
        raise SystemExit("ingest failed (exit 2)")

    monkeypatch.setattr(decode_events, "cmd_ingest", boom)
    with pytest.raises(SystemExit):
        sr.main()
    st = sr.read_status()
    assert st["last_sync_ok"] is False
    assert st["last_error"] == "ingest failed (exit 2)"
    assert not sr.LOCK_DIR.exists()


def test_decode_error_is_reported(sr, monkeypatch):
    session_results(monkeypatch, 1)

    def bad(*a, **k):
        raise ValueError("bad frame")

    monkeypatch.setattr(decode_events, "cmd_decode", bad)
    assert sr.main() == 1
    assert sr.read_status()["last_error"] == "ValueError: bad frame"


# --- main(): locks -----------------------------------------------------------

def test_running_daemon_skips_the_one_shot(sr, monkeypatch, capsys):
    calls = session_results(monkeypatch, 1)
    (sr.HERE / ".daemon.lock").write_text(f"{os.getpid()}\n")
    assert sr.main() == 0
    assert calls == [] and not sr.STATUS_FILE.exists()
    assert "daemon is running" in capsys.readouterr().out


def test_fresh_lock_skips(sr, monkeypatch, capsys):
    calls = session_results(monkeypatch, 1)
    sr.LOCK_DIR.mkdir()
    assert sr.main() == 0
    assert calls == []
    assert sr.LOCK_DIR.exists()  # someone else's lock is left alone
    assert "another sync is running" in capsys.readouterr().out


def test_stale_lock_is_broken(sr, monkeypatch):
    calls = session_results(monkeypatch, 2)
    sr.LOCK_DIR.mkdir()
    old = time.time() - 3600
    os.utime(sr.LOCK_DIR, (old, old))
    assert sr.main() == 0
    assert calls == [1]
    assert not sr.LOCK_DIR.exists()


def age_lock(lock, seconds):
    old = time.time() - seconds
    os.utime(lock, (old, old))


def hook_first_lock_id(sr, monkeypatch, before):
    """Run before() just before the first _lock_id() look at a held lock."""
    real = sr._lock_id
    state = {"done": False}

    def hooked():
        if not state["done"]:
            state["done"] = True
            found = real()
            before()
            return found
        return real()

    monkeypatch.setattr(sr, "_lock_id", hooked)


def test_lock_released_between_mkdir_and_stat_is_taken(sr, monkeypatch):
    """The holder finishes between our failed mkdir and the look at its
    lock: the run takes the free lock, no crash."""
    calls = session_results(monkeypatch, 1)
    sr.LOCK_DIR.mkdir()
    real = sr._lock_id
    state = {"done": False}

    def released():
        if not state["done"]:
            state["done"] = True
            sr.LOCK_DIR.rmdir()
        return real()

    monkeypatch.setattr(sr, "_lock_id", released)
    assert sr.main() == 0
    assert calls == [1]
    assert not sr.LOCK_DIR.exists()


def test_stale_lock_broken_by_another_run_first(sr, monkeypatch):
    """Two runs find the same stale lock; the other one removes it first."""
    calls = session_results(monkeypatch, 1)
    sr.LOCK_DIR.mkdir()
    age_lock(sr.LOCK_DIR, 3600)
    hook_first_lock_id(sr, monkeypatch, sr.LOCK_DIR.rmdir)
    assert sr.main() == 0
    assert calls == [1]
    assert not sr.LOCK_DIR.exists()


def test_stale_lock_retaken_before_we_break_it_is_left_alone(sr, monkeypatch):
    """Two runs find the same stale lock. The other run breaks it and takes
    a new lock before we get to it. We must not remove that new lock."""
    calls = session_results(monkeypatch, 1)
    lock = sr.LOCK_DIR
    lock.mkdir()
    age_lock(lock, 3600)

    def other_run_breaks_and_retakes():
        lock.rmdir()
        lock.mkdir()

    hook_first_lock_id(sr, monkeypatch, other_run_breaks_and_retakes)
    assert sr.main() == 0
    assert calls == []
    assert sr.read_skip()["reason"] == "busy"
    assert lock.exists()  # the other run's lock is still there
    assert time.time() - lock.stat().st_mtime < 60  # and it is the new one
    assert sorted(p.name for p in lock.parent.glob(".sync.lock*")) == [".sync.lock"]


def test_stale_lock_retaken_after_we_break_it_skips(sr, monkeypatch):
    """We break the stale lock; the other run takes it again before our
    mkdir. We skip as busy instead of crashing."""
    calls = session_results(monkeypatch, 1)
    lock = sr.LOCK_DIR
    lock.mkdir()
    age_lock(lock, 3600)
    real_remove = sr._remove_lock_if

    def broken_then_retaken(expected):
        real_remove(expected)
        lock.mkdir()  # the other run's mkdir

    monkeypatch.setattr(sr, "_remove_lock_if", broken_then_retaken)
    assert sr.main() == 0
    assert calls == []
    assert sr.read_skip()["reason"] == "busy"
    assert lock.exists()  # the other run's lock is left alone


def test_run_does_not_remove_a_lock_taken_after_its_own_was_broken(sr, monkeypatch):
    """A run that outlives LOCK_STALE_S has its lock broken and retaken by
    another run; at the end it must leave the other run's lock alone."""
    lock = sr.LOCK_DIR

    def slow_session():
        lock.rmdir()  # another run breaks ours as stale ...
        lock.mkdir()  # ... and takes its own
        age_lock(lock, -5)  # a different mtime than ours, as in real life
        return 1

    monkeypatch.setattr(sr, "run_ring_session", slow_session)
    assert sr.main() == 0
    assert lock.exists()
    assert sorted(p.name for p in lock.parent.glob(".sync.lock*")) == [".sync.lock"]


def test_remove_lock_if_puts_back_a_different_lock(sr):
    sr.LOCK_DIR.mkdir()
    before = sr._lock_id()
    sr._remove_lock_if((before[0], before[1] - 1))
    assert sr._lock_id() == before
    assert sorted(p.name for p in sr.LOCK_DIR.parent.glob(".sync.lock*")) == [".sync.lock"]


# A run that finds the lock held must say so where the backend can read it;
# printing to sync.log alone left "Sync now" doing nothing with no reason.
def test_skip_on_held_lock_records_why(sr, monkeypatch):
    session_results(monkeypatch, 1)
    sr.LOCK_DIR.mkdir()
    assert sr.main() == 0
    skip = sr.read_skip()
    assert skip["reason"] == "busy"
    assert "another sync is running" in skip["detail"]
    assert skip["at"].endswith("+00:00")
    assert not sr.STATUS_FILE.exists()  # the running sync owns ring_status.json


def test_a_run_that_takes_the_lock_clears_an_old_skip(sr, monkeypatch):
    session_results(monkeypatch, 1)
    sr.SKIP_FILE.write_text('{"reason": "busy"}')
    assert sr.main() == 0
    assert sr.read_skip() is None
