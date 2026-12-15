"""ring_daemon: its PID lock and the offline ingest that runs while the ring
is out of reach. The BLE loop itself needs a ring and is not covered."""
from __future__ import annotations

import os

import pytest

import ring_daemon
import sync_ring


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setattr(ring_daemon, "DAEMON_LOCK", tmp_path / ".daemon.lock")
    monkeypatch.setattr(ring_daemon, "EVENTS_FILE", tmp_path / "events.jsonl")
    monkeypatch.setattr(sync_ring, "STATUS_FILE", tmp_path / "ring_status.json")
    monkeypatch.setattr(ring_daemon, "LAST_INGEST_MONO", 0.0)
    monkeypatch.setattr(ring_daemon, "LAST_INGEST_SIZE", -1)
    monkeypatch.setattr(ring_daemon.time, "monotonic", lambda: 10_000.0)
    return ring_daemon


def test_lock_is_taken_and_released(daemon):
    assert daemon.acquire_lock() is True
    assert daemon.DAEMON_LOCK.read_text().strip() == str(os.getpid())
    daemon.release_lock()
    assert not daemon.DAEMON_LOCK.exists()


def test_live_holder_blocks_a_second_daemon(daemon, monkeypatch):
    daemon.DAEMON_LOCK.write_text("4242\n")
    monkeypatch.setattr(daemon, "pid_alive", lambda pid: pid == 4242)
    assert daemon.acquire_lock() is False
    assert daemon.DAEMON_LOCK.read_text() == "4242\n"


@pytest.mark.parametrize("content", ["999999999\n", "garbage", ""])
def test_dead_or_garbled_lock_is_replaced(daemon, content):
    daemon.DAEMON_LOCK.write_text(content)
    assert daemon.acquire_lock() is True
    assert daemon.DAEMON_LOCK.read_text().strip() == str(os.getpid())


def test_release_leaves_someone_elses_lock(daemon):
    daemon.DAEMON_LOCK.write_text("4242\n")
    daemon.release_lock()
    assert daemon.DAEMON_LOCK.exists()


def test_offline_ingest_runs_once_per_new_data(daemon, monkeypatch):
    runs = []
    monkeypatch.setattr(daemon, "run_pipeline", lambda: runs.append(1))
    daemon.EVENTS_FILE.write_text("x\n")
    daemon.maybe_ingest_offline()
    assert runs == [1]
    st = sync_ring.read_status()
    assert st["last_sync_ok"] is True and st["phase"] == "reconnect_wait"
    # throttled: same clock, nothing happens
    daemon.maybe_ingest_offline()
    # later, but the file did not grow: still nothing
    monkeypatch.setattr(daemon.time, "monotonic", lambda: 20_000.0)
    daemon.maybe_ingest_offline()
    assert runs == [1]


def test_offline_ingest_failure_is_reported_not_raised(daemon, monkeypatch, capsys):
    def boom():
        raise RuntimeError("db locked")

    monkeypatch.setattr(daemon, "run_pipeline", boom)
    daemon.EVENTS_FILE.write_text("x\n")
    daemon.maybe_ingest_offline()
    assert sync_ring.read_status()["last_error"] == "ingest: RuntimeError: db locked"
    assert "db locked" in capsys.readouterr().err


def test_offline_ingest_without_events_file_does_nothing(daemon, monkeypatch):
    monkeypatch.setattr(daemon, "run_pipeline", lambda: pytest.fail("ran"))
    daemon.maybe_ingest_offline()
    assert not sync_ring.STATUS_FILE.exists()


def test_ingest_that_exits_is_reported_and_the_daemon_carries_on(
        daemon, monkeypatch):
    """cmd_ingest ends with sys.exit when it fails or times out; in the
    daemon that must become a reported error, not the end of the process."""
    import decode_events
    steps = []
    monkeypatch.setattr(decode_events, "cmd_decode", lambda *a, **k: steps.append("decode"))
    monkeypatch.setattr(decode_events, "cmd_export", lambda *a, **k: steps.append("export"))
    monkeypatch.setattr(decode_events, "rotate_events", lambda *a, **k: steps.append("rotate"))

    def stuck(*a, **k):
        raise SystemExit("ingest stopped after 600 s without finishing; "
                         "the next run ingests again")

    monkeypatch.setattr(decode_events, "cmd_ingest", stuck)
    daemon.EVENTS_FILE.write_text("x\n")
    daemon.maybe_ingest_offline()  # must not raise SystemExit
    assert steps == ["decode", "export"]  # nothing rotated away
    st = sync_ring.read_status()
    assert st["last_error"] == (
        "ingest: PipelineError: ingest stopped after 600 s without "
        "finishing; the next run ingests again")
    assert daemon.LAST_INGEST_SIZE == -1  # retried when the throttle allows
