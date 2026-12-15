"""A real sync_ring.main() run in its own process, for test_sync_lock_race.py.

    python tests/sync_ring_child.py <dir> <hold seconds> [<go file>]

Every file sync_ring writes goes to <dir>; the Bluetooth session and the
decode/ingest steps are stubbed. The stub session writes ran-<pid> and
then holds the run (and so the lock) for <hold seconds>. With a go file,
the process writes ready-<pid> and waits for the go file before main(),
so several processes can be released at the same moment. With
SYNC_CHILD_DEADLINE_S set, the run's deadline is that many seconds.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "ringlink")]

import decode_events  # noqa: E402
import sync_ring  # noqa: E402


def main() -> int:
    d = Path(sys.argv[1])
    hold = float(sys.argv[2])
    go = Path(sys.argv[3]) if len(sys.argv) > 3 else None

    sync_ring.HERE = d
    sync_ring.STATUS_FILE = d / "ring_status.json"
    sync_ring.LOCK_FILE = d / ".sync.flock"
    sync_ring.SKIP_FILE = d / "sync_skip.json"
    sync_ring.CURSOR_FILE = d / "ring_cursor.txt"
    sync_ring.EVENTS_FILE = d / "events.jsonl"
    sync_ring.BATTERY_LOG = d / "battery_log.jsonl"
    # One try only: a loser must not wait out the winner's hold and then
    # run after it; the test asks who got the lock at the start.
    sync_ring.LOCK_TRIES = 1
    if os.environ.get("SYNC_CHILD_DEADLINE_S"):
        sync_ring.RUN_DEADLINE_S = float(os.environ["SYNC_CHILD_DEADLINE_S"])
    for step in ("cmd_decode", "cmd_export", "cmd_ingest"):
        setattr(decode_events, step, lambda *a, **k: None)

    def session() -> int:
        (d / f"ran-{os.getpid()}").write_text(f"{time.time()}\n")
        time.sleep(hold)
        return 1

    sync_ring.run_ring_session = session

    if go is not None:
        (d / f"ready-{os.getpid()}").touch()
        deadline = time.monotonic() + 30
        while not go.exists():
            if time.monotonic() > deadline:
                return 3
            time.sleep(0.001)
    return sync_ring.main()


if __name__ == "__main__":
    sys.exit(main())
