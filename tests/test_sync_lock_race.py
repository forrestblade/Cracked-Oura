"""The sync lock across real processes: runs that start at the same moment,
and a run killed while it holds the lock. Each process runs sync_ring.main()
through tests/sync_ring_child.py with the Bluetooth session stubbed."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend.src.sync_lock import lock_held

CHILD = Path(__file__).with_name("sync_ring_child.py")


def start(d: Path, hold: float, go: Path | None = None,
          deadline: float | None = None,
          **child_env: str) -> subprocess.Popen:
    args = [sys.executable, str(CHILD), str(d), str(hold)]
    if go is not None:
        args.append(str(go))
    env = dict(os.environ)
    if deadline is not None:
        env["SYNC_CHILD_DEADLINE_S"] = str(deadline)
    env.update({f"SYNC_CHILD_{k.upper()}": v for k, v in child_env.items()})
    return subprocess.Popen(args, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, env=env)


def wait_for(cond, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.01)


def race(d: Path, n: int, hold: float = 1.0) -> list[Path]:
    """Start n runs, release them together, and return the ran-* files."""
    go = d / "go"
    procs = [start(d, hold, go) for _ in range(n)]
    try:
        wait_for(lambda: len(list(d.glob("ready-*"))) == n)
        go.touch()
        for p in procs:
            out, _ = p.communicate(timeout=30)
            assert p.returncode == 0, out
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait()
    return sorted(d.glob("ran-*"))


@pytest.mark.parametrize("n", [2, 4])
def test_runs_started_together_exactly_one_runs(tmp_path, n):
    ran = race(tmp_path, n)
    assert len(ran) == 1
    assert '"reason": "busy"' in (tmp_path / "sync_skip.json").read_text()
    assert not lock_held(tmp_path / ".sync.flock")


def test_lock_of_a_killed_run_does_not_block_the_next(tmp_path):
    """A run killed mid-sync (no finally, no cleanup) leaves the lock file
    but not the lock; the next runs start at once, and still only one of
    two that start together gets it. This is the case where the old
    directory lock let two runs both break a stale lock and both run."""
    victim = start(tmp_path, hold=600)
    try:
        wait_for(lambda: len(list(tmp_path.glob("ran-*"))) == 1)
        assert lock_held(tmp_path / ".sync.flock")
    finally:
        victim.kill()  # SIGKILL on POSIX, TerminateProcess on Windows
        victim.wait(timeout=10)
    # The OS drops the lock when the process is gone (on Windows it may
    # take a moment, so wait briefly rather than assume).
    wait_for(lambda: not lock_held(tmp_path / ".sync.flock"), timeout=5)
    for f in tmp_path.glob("ran-*"):
        f.unlink()

    assert len(race(tmp_path, 2)) == 1


def test_a_hung_run_is_stopped_at_its_deadline(tmp_path):
    """A run that hangs but stays alive (the should-fix from review): the
    deadline ends the process, which frees the lock, and the status says
    why. Nobody kills it here."""
    hung = start(tmp_path, hold=600, deadline=1.5)
    try:
        wait_for(lambda: len(list(tmp_path.glob("ran-*"))) == 1)
        assert lock_held(tmp_path / ".sync.flock")
        out, _ = hung.communicate(timeout=20)
    finally:
        if hung.poll() is None:
            hung.kill()
            hung.wait()
    assert hung.returncode == 124, out
    assert not lock_held(tmp_path / ".sync.flock")
    st = json.loads((tmp_path / "ring_status.json").read_text())
    assert st["state"] == "idle" and st["last_sync_ok"] is False
    assert "deadline" in st["last_error"]
    for f in tmp_path.glob("ran-*"):
        f.unlink()

    assert len(race(tmp_path, 2)) == 1


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(sys.platform == "win32",
                    reason="os.kill(pid, 0) is a liveness check on POSIX only")
def test_no_ingest_outlives_the_run_deadline(tmp_path):
    """The other should-fix from review: a run its deadline ended left the
    ingest child running on its own (os._exit does not take children with
    it), free to load into the database beside the next run's ingest. The
    ingest is now killed INGEST_MARGIN_S before the deadline, so the run
    ends by itself and its stuck child is gone. Deadline 10 s, margin 3 s:
    the child gets about 6.5 s, and sleeps 60."""
    run = start(tmp_path, hold=0.5, deadline=10, hang_ingest="1",
                ingest_margin_s="3")
    try:
        out, _ = run.communicate(timeout=60)
    finally:
        if run.poll() is None:
            run.kill()
            run.wait()
    pids = [int(f.name.split("-")[1]) for f in tmp_path.glob("ingest-[0-9]*")]
    left = [p for p in pids if alive(p)]
    for p in left:  # never leave a stray child behind, pass or fail
        os.kill(p, 9)
    assert len(pids) == 1, out
    assert left == [], "the ingest child outlived its run"
    assert not (tmp_path / "ingest-done").exists()
    # The run stopped the ingest itself; the deadline never fired.
    assert run.returncode == 1, out
    st = json.loads((tmp_path / "ring_status.json").read_text())
    assert st["last_sync_ok"] is False
    assert st["last_error"].startswith("ingest stopped after"), st
    assert not lock_held(tmp_path / ".sync.flock")
