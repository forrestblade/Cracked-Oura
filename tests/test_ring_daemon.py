"""ring_daemon: its PID lock, the offline ingest that runs while the ring
is out of reach, the steady-state loop and the reconnect loop. The ring is
a stub that records calls; real BLE needs a ring and is not covered."""
from __future__ import annotations

import json
import os
import sys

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


def test_offline_ingest_waits_out_its_throttle_even_with_new_frames(
        daemon, monkeypatch):
    runs = []
    monkeypatch.setattr(daemon, "run_pipeline", lambda: runs.append(1))
    daemon.EVENTS_FILE.write_text("x\n")
    daemon.maybe_ingest_offline()
    daemon.EVENTS_FILE.write_text("x\ny\n")
    daemon.maybe_ingest_offline()  # same clock: inside the 5 min
    assert runs == [1]
    monkeypatch.setattr(daemon.time, "monotonic",
                        lambda: 10_000.0 + daemon.INGEST_INTERVAL_S)
    daemon.maybe_ingest_offline()
    assert runs == [1, 1]


def test_offline_ingest_success_clears_the_last_error(daemon, monkeypatch):
    monkeypatch.setattr(daemon, "run_pipeline", lambda: None)
    sync_ring.write_status("live", last_error="ingest: RuntimeError: db locked")
    daemon.EVENTS_FILE.write_text("x\n")
    daemon.maybe_ingest_offline()
    assert sync_ring.read_status()["last_error"] is None


def test_pipeline_rotates_events_only_after_ingest(daemon, monkeypatch):
    import decode_events
    steps = []
    for name in ("cmd_decode", "cmd_export", "cmd_ingest", "rotate_events"):
        monkeypatch.setattr(decode_events, name,
                            lambda *a, _n=name, **k: steps.append(_n))
    daemon.run_pipeline()
    assert steps == ["cmd_decode", "cmd_export", "cmd_ingest", "rotate_events"]


# --- steady_state(): the held link -------------------------------------------

class StopLoop(Exception):
    pass


class DaemonRing:
    """Stands in for a connected OuraRing. `frames[i]` is what the i-th
    drain yields (default none), as one batch ending at cursor 1000 * (i+1).
    The drain after `cycles` drains ends the loop."""

    def __init__(self, cycles, frames=(), level=55):
        self.cycles = cycles
        self.frames = list(frames)
        self.level = level
        self.calls = []
        self.drains = 0

    def battery(self):
        self.calls.append("battery")
        return (self.level,)

    def data_flush(self):
        self.calls.append("data_flush")

    def sync_time(self):
        self.calls.append("sync_time")

    def request(self, cmd, done=None, timeout=None):
        self.calls.append(("request", bytes(cmd).hex()))

    def drain_events(self, start_ds, on_batch=None):
        if self.drains == self.cycles:
            raise StopLoop
        n = self.frames[self.drains] if self.drains < len(self.frames) else 0
        self.drains += 1
        self.calls.append(("drain", start_ds))
        for i in range(n):
            yield 0x50, b"", bytes([0x50, i])
        if n:
            on_batch(1000 * self.drains)


@pytest.fixture
def steady(daemon, tmp_path, monkeypatch):
    """steady_state with a clock that the 20 s flush sleep moves on, and
    the pipeline recorded instead of run."""
    monkeypatch.setattr(daemon, "BATTERY_LOG", tmp_path / "battery_log.jsonl")
    monkeypatch.setattr(daemon, "SOFT_RESET_FLAG", tmp_path / "soft_reset.request")
    monkeypatch.setattr(sync_ring, "CURSOR_FILE", tmp_path / "ring_cursor.txt")
    clock = [10_000.0]
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if s == daemon.FLUSH_INTERVAL_S:
            clock[0] += s

    monkeypatch.setattr(daemon.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(daemon.time, "sleep", sleep)
    ingests = []
    sizes = []
    monkeypatch.setattr(daemon, "run_pipeline",
                        lambda: (ingests.append(sync_ring.read_status()
                                                .get("pending_frames")),
                                 sizes.append(daemon.EVENTS_FILE.stat().st_size)))

    def run(ring):
        with pytest.raises(StopLoop):
            daemon.steady_state(ring)
        return ring

    daemon.run = run
    daemon.sleeps = sleeps
    daemon.ingests = ingests
    daemon.sizes = sizes
    return daemon


def test_first_cycle_probes_battery_then_flushes_and_drains(steady):
    sync_ring.write_cursor(100_000)
    ring = steady.run(DaemonRing(1))
    # (the last flush is the next cycle's, whose drain ends the test)
    assert ring.calls == ["battery", "data_flush", ("drain", 100_000 - 36_000),
                          "data_flush"]
    st = sync_ring.read_status()
    assert st["state"] == "live" and st["connected"] is True
    assert st["battery"] == 55
    assert steady.sleeps == [steady.FLUSH_INTERVAL_S]


def test_battery_is_probed_every_15_minutes(steady):
    # 46 cycles of 20 s: the 46th starts 15 min after the first
    ring = steady.run(DaemonRing(46))
    assert ring.calls.count("battery") == 2
    assert [x["level"] for x in map(
        json.loads, steady.BATTERY_LOG.read_text().splitlines())] == [55, 55]


def test_time_is_synced_after_an_hour(steady):
    ring = steady.run(DaemonRing(180))
    assert ring.calls.count("sync_time") == 0
    ring = steady.run(DaemonRing(181))
    assert ring.calls.count("sync_time") == 1


def test_subscription_is_toggled_every_third_cycle(steady):
    ring = steady.run(DaemonRing(6))
    toggles = [c[1] for c in ring.calls if c[0] == "request"]
    assert toggles == ["160100", "160102"] * 2
    assert steady.sleeps.count(2.5) == 2


def test_drained_frames_move_the_cursor(steady):
    steady.run(DaemonRing(1, frames=[3]))
    assert sync_ring.read_cursor() == 1000
    assert len(steady.EVENTS_FILE.read_text().splitlines()) == 3


def test_frames_are_ingested_at_most_every_5_minutes(steady):
    # 2 frames in cycle 1 are ingested at once; one per cycle after that
    # waits for the throttle: cycle 16 is 300 s after cycle 1.
    steady.run(DaemonRing(17, frames=[2] + [1] * 16))
    assert steady.ingests == [2, 15]
    st = sync_ring.read_status()
    assert st["last_frames"] == 15 and st["pending_frames"] == 1
    # what the offline ingest compares against: the file as last ingested
    assert steady.LAST_INGEST_SIZE == steady.sizes[-1]


def test_no_ingest_without_new_frames(steady):
    steady.run(DaemonRing(3))
    assert steady.ingests == []


def test_soft_reset_request_is_sent_once(steady):
    steady.SOFT_RESET_FLAG.touch()
    ring = steady.run(DaemonRing(2))
    assert [c for c in ring.calls if c[0] == "request"] == [
        ("request", "0e01ff")]
    assert not steady.SOFT_RESET_FLAG.exists()


# --- main(): connect, reconnect, dongle resets ----------------------------------

class LinkRing:
    """One connect attempt. `fail_at` is "connect" or "steady" (where
    `exc` is raised), or None for a link that stops on KeyboardInterrupt."""

    def __init__(self, fail_at=None, exc=None):
        self.fail_at, self.exc = fail_at, exc
        self.calls = []

    def open(self):
        self.calls.append("open")

    def connect(self, **kw):
        self.calls.append("connect")
        if self.fail_at == "connect":
            raise self.exc

    def authenticate(self, key):
        self.calls.append(("authenticate", key))

    def engage_data_plane(self):
        self.calls.append("engage_data_plane")

    def sync_time(self):
        self.calls.append("sync_time")

    def close(self):
        self.calls.append("close")


@pytest.fixture
def links(daemon, monkeypatch):
    """main() over a list of LinkRings; when they run out, the next
    connect is interrupted (Ctrl-C) and main returns."""
    import types
    rings = []
    used = []

    def make(port):
        if not rings:
            raise KeyboardInterrupt
        used.append(rings.pop(0))
        return used[-1]

    def steady_state(ring):
        if ring.fail_at == "steady":
            raise ring.exc
        raise KeyboardInterrupt

    fake = types.SimpleNamespace(OuraRing=make, pick_port=lambda p: None,
                                 load_key=lambda: b"key")
    monkeypatch.setitem(sys.modules, "oura_ring", fake)
    monkeypatch.setattr(daemon, "steady_state", steady_state)
    sleeps, resets, offline = [], [], []
    monkeypatch.setattr(daemon.time, "sleep", sleeps.append)
    monkeypatch.setattr(daemon, "reset_dongle_usb", lambda: resets.append(1))
    monkeypatch.setattr(daemon, "maybe_ingest_offline",
                        lambda: offline.append(1))
    return types.SimpleNamespace(rings=rings, used=used, sleeps=sleeps,
                                 resets=resets, offline=offline)


def test_daemon_connects_like_the_phone_and_cleans_up(daemon, links):
    links.rings.append(LinkRing())
    assert daemon.main() == 0
    assert links.used[0].calls == [
        "open", "connect", ("authenticate", b"key"), "engage_data_plane",
        "sync_time", "close"]
    assert not daemon.DAEMON_LOCK.exists()
    st = sync_ring.read_status()
    assert st["state"] == "idle" and st["connected"] is False


def test_unreachable_ring_backs_off_and_ingests_meanwhile(daemon, links):
    links.rings.extend(LinkRing("connect", TimeoutError("scan found nothing"))
                       for _ in range(7))
    assert daemon.main() == 0
    assert links.sleeps == [5, 10, 20, 40, 60, 60, 60]
    assert links.offline == [1] * 7
    assert all(r.calls[-1] == "close" for r in links.used)
    assert sync_ring.read_status()["state"] == "idle"


def test_backoff_starts_over_after_a_connection(daemon, links):
    links.rings.extend([LinkRing("connect", TimeoutError("scan")),
                        LinkRing("connect", TimeoutError("scan")),
                        LinkRing("steady", OSError("link lost"))])
    assert daemon.main() == 0
    assert links.sleeps == [5, 10, 5]


def test_wedged_dongle_is_reset_twice_then_backed_off(daemon, links):
    wedge = RuntimeError("NRF_ERROR_SD_RPC_H5_TRANSPORT_STATE")
    links.rings.extend(LinkRing("connect", wedge) for _ in range(3))
    assert daemon.main() == 0
    assert links.resets == [1, 1]
    assert links.sleeps == [5]
    assert sync_ring.read_status()["state"] == "idle"


def test_dongle_reset_budget_returns_after_a_connection(daemon, links):
    wedge = RuntimeError("H5_TRANSPORT")
    links.rings.extend([LinkRing("connect", wedge), LinkRing("connect", wedge),
                        LinkRing("steady", wedge), LinkRing("connect", wedge)])
    assert daemon.main() == 0
    assert links.resets == [1, 1, 1, 1]
    assert links.sleeps == []


def test_second_daemon_does_not_start(daemon, monkeypatch, capsys):
    daemon.DAEMON_LOCK.write_text(f"{os.getpid()}\n")
    assert daemon.main() == 0
    assert "already running" in capsys.readouterr().out
    assert daemon.DAEMON_LOCK.exists()
