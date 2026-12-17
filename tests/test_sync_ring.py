"""sync_ring: status file, cursor, lock handling and how a run reports
success and failure. The BLE session is replaced by a stub, so no ring,
dongle or key is needed."""
from __future__ import annotations

import json
import os
import sys
import time

import pytest

import decode_events
import sync_ring
from backend.src.sync_lock import lock_held, release, try_lock


@pytest.fixture
def sr(tmp_path, monkeypatch):
    """sync_ring with every file it writes redirected to tmp_path, sleeps
    recorded instead of slept, and the decode/export/ingest steps stubbed."""
    monkeypatch.setattr(sync_ring, "HERE", tmp_path)
    monkeypatch.setattr(sync_ring, "STATUS_FILE", tmp_path / "ring_status.json")
    monkeypatch.setattr(sync_ring, "LOCK_FILE", tmp_path / ".sync.flock")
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
    assert sr._held is None and not lock_held(sr.LOCK_FILE)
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
    assert not lock_held(sr.LOCK_FILE)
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

    def boom(**kwargs):
        raise SystemExit("ingest failed (exit 2)")

    monkeypatch.setattr(decode_events, "cmd_ingest", boom)
    with pytest.raises(SystemExit):
        sr.main()
    st = sr.read_status()
    assert st["last_sync_ok"] is False
    assert st["last_error"] == "ingest failed (exit 2)"
    assert not lock_held(sr.LOCK_FILE)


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


@pytest.fixture
def other_run(sr):
    """Another run holding the lock (a second descriptor conflicts with
    ours even in the same process, as it would from another process)."""
    fd = try_lock(sr.LOCK_FILE)
    assert fd is not None
    yield fd
    try:
        release(fd)
    except OSError:
        pass  # the test released it already


def test_held_lock_skips_after_retrying(sr, monkeypatch, capsys, other_run):
    calls = session_results(monkeypatch, 1)
    assert sr.main() == 0
    assert calls == []
    assert sr.sleeps == [sr.LOCK_WAIT_S] * (sr.LOCK_TRIES - 1)
    assert lock_held(sr.LOCK_FILE)  # the other run's lock is untouched
    assert "another sync is running" in capsys.readouterr().out


def test_lock_freed_while_retrying_is_taken(sr, monkeypatch, other_run):
    """The backend's lock_held() look, or a run just ending, holds the lock
    for an instant; a run starting then waits it out instead of skipping."""
    calls = session_results(monkeypatch, 1)
    monkeypatch.setattr(sr.time, "sleep", lambda s: release(other_run))
    assert sr.main() == 0
    assert calls == [1]
    assert sr.read_skip() is None


def test_lock_file_left_by_an_earlier_run_does_not_block(sr, monkeypatch):
    """The file stays after a run; only a held lock counts, however old."""
    calls = session_results(monkeypatch, 1, 2)
    assert sr.main() == 0
    assert sr.LOCK_FILE.exists()
    old = time.time() - 3600
    os.utime(sr.LOCK_FILE, (old, old))
    assert sr.main() == 0
    assert calls == [1, 1]


def test_lock_directory_from_an_older_version_is_ignored(sr, monkeypatch):
    calls = session_results(monkeypatch, 1)
    (sr.HERE / ".sync.lock").mkdir()  # fresh, as an old version left it
    assert sr.main() == 0
    assert calls == [1]


# A run that finds the lock held must say so where the backend can read it;
# printing to sync.log alone left "Sync now" doing nothing with no reason.
def test_skip_on_held_lock_records_why(sr, monkeypatch, other_run):
    session_results(monkeypatch, 1)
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


# --- run_ring_session(): what a run killed mid-drain leaves behind ----------

class FakeRing:
    """Stands in for oura_ring.OuraRing: two batches of two frames each."""

    def __call__(self, port):
        return self

    def open(self):
        pass

    def connect(self, **kw):
        pass

    def authenticate(self, key):
        pass

    def engage_data_plane(self):
        pass

    def battery(self):
        return (80,)

    def data_flush(self):
        pass

    def sync_time(self):
        pass

    def close(self):
        pass

    def drain_events(self, start_ds, on_batch=None):
        for b in range(2):
            for i in range(2):
                yield 0x50, b"", bytes([b, i])
            on_batch(100 * (b + 1))


def test_drained_frames_are_on_disk_before_the_cursor_moves(sr, monkeypatch):
    """The cursor is saved at each batch; a run killed right after (by the
    deadline, a crash or Task Manager) must not have frames still sitting in
    a write buffer, or the next run starts past events never written."""
    import types
    ring = FakeRing()
    on_disk = []
    save = sr.write_cursor

    def write_cursor(cursor):
        f = sr.EVENTS_FILE
        on_disk.append(f.read_text().count("\n") if f.exists() else 0)
        save(cursor)

    monkeypatch.setattr(sr, "write_cursor", write_cursor)
    fake = types.SimpleNamespace(OuraRing=ring, pick_port=lambda p: None,
                                 load_key=lambda: b"k")
    monkeypatch.setitem(sys.modules, "oura_ring", fake)
    assert sr.run_ring_session() == 4
    assert on_disk == [2, 4]
    assert sr.read_cursor() == 200


# --- the run deadline ----------------------------------------------------------

def test_deadline_reports_why_and_frees_the_lock(sr, monkeypatch, capsys):
    exits = []

    def fake_exit(code):
        exits.append(code)
        raise SystemExit(code)

    monkeypatch.setattr(sr.os, "_exit", fake_exit)
    monkeypatch.setattr(sr, "_run_over", False)
    assert sr.take_lock()
    sr.write_status("syncing", phase="draining", connected=True)
    with pytest.raises(SystemExit):
        sr.deadline_hit()
    assert exits == [sr.DEADLINE_EXIT_CODE]
    assert sr._held is None and not lock_held(sr.LOCK_FILE)
    st = sr.read_status()
    assert st["state"] == "idle" and st["last_sync_ok"] is False
    assert st["connected"] is False and st["phase"] is None
    assert st["last_error"] == (
        "sync stopped at its 30 min deadline (stuck in phase draining);"
        " the next sync starts afresh")
    assert "30 min deadline" in capsys.readouterr().out


def test_deadline_is_called_off_when_the_run_ends(sr, monkeypatch):
    import threading
    session_results(monkeypatch, 3)
    exits = []
    monkeypatch.setattr(sr.os, "_exit", exits.append)
    monkeypatch.setattr(sr, "RUN_DEADLINE_S", 0.05)
    # a 50 ms deadline leaves no time to ingest; this test is about the timer
    monkeypatch.setattr(sr, "ingest_timeout", lambda limit: limit)
    assert sr.main() == 0
    threading.Event().wait(0.3)  # time.sleep is stubbed by the fixture
    assert exits == []
    assert sr.read_status()["last_sync_ok"] is True
    assert not any(isinstance(t, threading.Timer) and t.is_alive()
                   for t in threading.enumerate())


def test_deadline_firing_as_the_run_ends_changes_nothing(sr, monkeypatch):
    session_results(monkeypatch, 3)
    exits = []
    monkeypatch.setattr(sr.os, "_exit", exits.append)
    assert sr.main() == 0
    sr.deadline_hit()  # the timer thread lost the race with end_run()
    assert exits == [] and sr.read_status()["last_sync_ok"] is True


def run_with_clock(sr, monkeypatch, minutes_in_session):
    """main() with a fake monotonic clock that the ring session moves on by
    `minutes_in_session`; returns the timeouts cmd_ingest was given."""
    clock = [1000.0]
    monkeypatch.setattr(sr.time, "monotonic", lambda: clock[0])

    def session():
        clock[0] += minutes_in_session * 60
        return 4

    monkeypatch.setattr(sr, "run_ring_session", session)
    timeouts = []
    monkeypatch.setattr(decode_events, "cmd_ingest",
                        lambda timeout=None: timeouts.append(timeout))
    return timeouts


def test_ingest_gets_its_full_timeout_early_in_the_run(sr, monkeypatch):
    timeouts = run_with_clock(sr, monkeypatch, 2)
    assert sr.main() == 0
    assert timeouts == [decode_events.INGEST_TIMEOUT_S]
    assert decode_events.INGEST_TIMEOUT_S < sr.RUN_DEADLINE_S


def test_ingest_late_in_the_run_is_cut_off_before_the_deadline(sr, monkeypatch):
    timeouts = run_with_clock(sr, monkeypatch, 25)
    assert sr.main() == 0
    # 30 min deadline, 25 min gone, 30 s margin
    assert timeouts == [5 * 60 - sr.INGEST_MARGIN_S]
    assert sr._deadline_at is None  # cleared when the run ends


def test_no_ingest_is_started_when_the_deadline_is_too_close(sr, monkeypatch):
    timeouts = run_with_clock(sr, monkeypatch, 29.5)
    with pytest.raises(SystemExit):
        sr.main()
    assert timeouts == []
    st = sr.read_status()
    assert st["last_sync_ok"] is False
    assert st["last_error"].startswith("no time left before the run deadline")
    assert not lock_held(sr.LOCK_FILE)


def test_ingest_timeout_outside_a_run_is_the_limit(sr):
    assert sr._deadline_at is None
    assert sr.ingest_timeout(123.0) == 123.0


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user")
def test_unopenable_lock_file_fails_the_run_with_a_reason(sr, monkeypatch, capsys):
    calls = session_results(monkeypatch, 1)
    sr.LOCK_FILE.write_text("")
    sr.LOCK_FILE.chmod(0o400)
    assert sr.main() == 1
    assert calls == []
    skip = sr.read_skip()
    assert skip["reason"] == "lock_error"
    assert str(sr.LOCK_FILE) in skip["detail"]
    assert "Permission denied" in skip["detail"]


# --- run_ring_session(): what one BLE session does, in order -----------------

class SessionRing:
    """Records the calls a session makes. `drains` holds, per drain_events
    call, the batches it yields: (cursor after the batch, [raw frames])."""

    def __init__(self, drains, level=63):
        self.calls = []
        self.drains = list(drains)
        self.level = level
        self.status_at_batch = []

    def __call__(self, port):
        return self

    def open(self):
        self.calls.append("open")

    def connect(self, **kw):
        self.calls.append("connect")

    def authenticate(self, key):
        self.calls.append(("authenticate", key))

    def engage_data_plane(self):
        self.calls.append("engage_data_plane")

    def battery(self):
        self.calls.append("battery")
        return (self.level,)

    def data_flush(self):
        self.calls.append("data_flush")

    def sync_time(self):
        self.calls.append("sync_time")

    def close(self):
        self.calls.append("close")

    def drain_events(self, start_ds, on_batch=None):
        self.calls.append(("drain", start_ds))
        for cursor, frames in self.drains.pop(0):
            for raw in frames:
                yield raw[0], b"", raw
            on_batch(cursor)
            self.status_at_batch.append(sync_ring.read_status())


def use_ring(monkeypatch, ring):
    import types
    fake = types.SimpleNamespace(OuraRing=ring, pick_port=lambda p: None,
                                 load_key=lambda: b"key")
    monkeypatch.setitem(sys.modules, "oura_ring", fake)
    return ring


def test_session_talks_to_the_ring_in_the_phones_order(sr, monkeypatch):
    sr.write_cursor(100_000)
    ring = use_ring(monkeypatch, SessionRing([[(120_000, [b"\x50\x01"])]]))
    assert sr.run_ring_session() == 1
    # Authenticated before anything else, battery before the flush, the
    # drain from an hour (36_000 ds) behind the saved cursor, time-sync
    # last, and the driver closed.
    assert ring.calls == [
        "open", "connect", ("authenticate", b"key"), "engage_data_plane",
        "battery", "data_flush", ("drain", 100_000 - 36_000), "sync_time",
        "close"]


def test_session_overlap_never_starts_before_zero(sr, monkeypatch):
    sr.write_cursor(1_000)
    ring = use_ring(monkeypatch, SessionRing([[(2_000, [b"\x50\x01"])]]))
    sr.run_ring_session()
    assert ("drain", 0) in ring.calls


def test_session_closes_the_driver_when_the_ring_fails(sr, monkeypatch):
    ring = SessionRing([])

    def refuse(key):
        raise RuntimeError("auth rejected")

    ring.authenticate = refuse
    use_ring(monkeypatch, ring)
    with pytest.raises(RuntimeError):
        sr.run_ring_session()
    assert ring.calls[-1] == "close"


def test_empty_incremental_drain_falls_back_to_a_full_drain(sr, monkeypatch):
    """A ring reboot can leave the saved cursor past ring time: the drain
    from it is empty, so the run drains everything once."""
    sr.write_cursor(500_000)
    ring = use_ring(monkeypatch, SessionRing(
        [[], [(700, [b"\x50\x01", b"\x50\x02"])]]))
    assert sr.run_ring_session() == 2
    assert [c for c in ring.calls if c[0] == "drain"] == [
        ("drain", 500_000 - 36_000), ("drain", 0)]
    assert sr.read_cursor() == 700


def test_full_drain_fallback_resets_the_cursor_even_if_it_finds_nothing(
        sr, monkeypatch):
    sr.write_cursor(500_000)
    use_ring(monkeypatch, SessionRing([[], []]))
    assert sr.run_ring_session() == 0
    assert sr.read_cursor() == 0


def test_an_empty_drain_from_zero_is_not_repeated(sr, monkeypatch):
    ring = use_ring(monkeypatch, SessionRing([[]]))
    assert sr.run_ring_session() == 0
    assert [c for c in ring.calls if c[0] == "drain"] == [("drain", 0)]


def test_session_appends_the_battery_level_and_reports_it(sr, monkeypatch):
    sr.BATTERY_LOG.write_text('{"ts": 1, "level": 90}\n')
    use_ring(monkeypatch, SessionRing([[]], level=63))
    sr.run_ring_session()
    lines = [json.loads(x) for x in sr.BATTERY_LOG.read_text().splitlines()]
    assert [x["level"] for x in lines] == [90, 63]
    assert sr.read_status()["battery"] == 63


def test_each_batch_refreshes_the_status_heartbeat(sr, monkeypatch):
    ring = use_ring(monkeypatch, SessionRing(
        [[(100, [b"\x50\x01"]), (200, [b"\x50\x02"])]]))
    sr.run_ring_session()
    assert [(s["phase"], s["cursor"]) for s in ring.status_at_batch] == [
        ("draining", 100), ("draining", 200)]


def test_drained_frames_are_saved_with_tag_and_raw_bytes(sr, monkeypatch):
    use_ring(monkeypatch, SessionRing([[(100, [b"\x6a\x03\xff", b"\x50\x00"])]]))
    sr.run_ring_session()
    lines = [json.loads(x) for x in sr.EVENTS_FILE.read_text().splitlines()]
    assert [(x["tag"], x["raw"]) for x in lines] == [(0x6A, "6a03ff"),
                                                     (0x50, "5000")]


# --- main(): what the status file says along the way ---------------------------

def record_statuses(sr, monkeypatch):
    seen = []
    real = sr.write_status

    def write_status(state, **fields):
        seen.append((state, fields))
        real(state, **fields)

    monkeypatch.setattr(sr, "write_status", write_status)
    return seen


def test_status_names_each_attempt_and_the_retry(sr, monkeypatch):
    seen = record_statuses(sr, monkeypatch)
    session_results(monkeypatch, OSError("link dropped"), 9)
    assert sr.main() == 0
    assert [(s, f.get("phase"), f.get("attempt")) for s, f in seen] == [
        ("syncing", "connecting", 1), ("syncing", "retry_wait", 1),
        ("syncing", "connecting", 2), ("syncing", "ingesting", None),
        ("idle", None, None)]
    assert seen[1][1]["last_error"] == "OSError: link dropped"
    assert seen[3][1]["frames_drained"] == 9


def test_status_shows_the_dongle_reset(sr, monkeypatch):
    seen = record_statuses(sr, monkeypatch)
    monkeypatch.setattr(sr, "reset_dongle_usb", lambda: True)
    session_results(monkeypatch, RuntimeError("H5_TRANSPORT"), 5)
    assert sr.main() == 0
    assert ("syncing", {"phase": "dongle_reset", "attempt": 1,
                        "last_error": "RuntimeError: H5_TRANSPORT"}) in seen


def test_dongle_is_reset_once_per_run(sr, monkeypatch):
    resets = []
    monkeypatch.setattr(sr, "reset_dongle_usb", lambda: resets.append(1) or True)
    monkeypatch.setattr(sr, "CONNECT_CYCLES", 1)
    calls = session_results(monkeypatch, RuntimeError("H5_TRANSPORT"),
                            RuntimeError("H5_TRANSPORT"), 5)
    assert sr.main() == 1
    assert resets == [1] and len(calls) == 2
    assert sr.read_status()["last_error"] == "RuntimeError: H5_TRANSPORT"


def test_pipeline_decodes_to_its_file_and_exports_warm_temperatures(
        sr, monkeypatch):
    session_results(monkeypatch, 1)
    args = []
    monkeypatch.setattr(decode_events, "cmd_decode",
                        lambda *a, **k: args.append(("decode", a, k)))
    monkeypatch.setattr(decode_events, "cmd_export",
                        lambda *a, **k: args.append(("export", a, k)))
    assert sr.main() == 0
    assert args == [
        ("decode", (sr.EVENTS_FILE, decode_events.DECODED_FILE), {}),
        ("export", (sr.EVENTS_FILE,), {"min_temp_c": 20.0})]


def test_lock_left_by_a_dead_daemon_does_not_skip_the_run(sr, monkeypatch):
    calls = session_results(monkeypatch, 1)
    (sr.HERE / ".daemon.lock").write_text("999999999\n")
    assert sr.main() == 0
    assert calls == [1]


# --- reset_dongle_usb() on Windows ---------------------------------------------

def windows_reset(sr, monkeypatch, returncode, consumed_at=None):
    """reset_dongle_usb() as on Windows: schtasks answers `returncode`, and
    the RingDongleReset task takes the flag file away at poll `consumed_at`
    (never, if None). Returns the function's result and the sleeps."""
    import subprocess
    import types
    monkeypatch.setattr(sr.sys, "platform", "win32")
    runs = []

    def run(cmd, **kw):
        runs.append(cmd)
        return types.SimpleNamespace(returncode=returncode)

    monkeypatch.setattr(subprocess, "run", run)
    flag = sr.HERE / "dongle_reset.request"
    flags_seen = []
    sleeps = []

    def sleep(s):
        flags_seen.append(flag.exists())
        sleeps.append(s)
        if consumed_at is not None and len(sleeps) == consumed_at:
            flag.unlink()

    monkeypatch.setattr(sr.time, "sleep", sleep)
    ok = sr.reset_dongle_usb()
    assert runs == [["schtasks", "/Run", "/TN", "RingDongleReset"]]
    assert flags_seen[0] is True  # the flag is there for the task to find
    return ok, sleeps


def test_windows_reset_through_schtasks(sr, monkeypatch):
    assert windows_reset(sr, monkeypatch, 0) == (True, [12])


def test_windows_reset_waits_for_the_task_to_take_the_flag(sr, monkeypatch):
    ok, sleeps = windows_reset(sr, monkeypatch, 1, consumed_at=10)
    assert ok is True
    assert sleeps == [15] * 10 + [15]


def test_windows_reset_gives_up_after_six_minutes(sr, monkeypatch):
    ok, sleeps = windows_reset(sr, monkeypatch, 1)
    assert ok is False
    assert sleeps == [15] * 24
