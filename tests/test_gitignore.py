"""Raw ring data, keys and runtime files that ringlink/ writes stay out of git."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

# Every file ringlink/ and the ring router write next to the scripts.
RING_FILES = [
    "oura_key.hex", "ring_bond.json", "ring_addr.txt",
    "events.jsonl", "events.archive.jsonl", "decoded_events.jsonl",
    "battery_log.jsonl", "ring_status.json", "ring_cursor.txt",
    "sync_skip.json", "profile.json", "baselines.json",
    "sync.log", "daemon.log", ".daemon.lock", ".sync.flock", ".sync.lock/x",
    ".sync.lock.stale-123-abcdef12",
    "soft_reset.request", "dongle_reset.request",
    "events.tmp", "ring_status.tmp", "ring_cursor.tmp", "sync_skip.tmp",
    "daemon.log.tmp", "export/oura_export_ring.zip",
    "export/oura-export/heartrate.csv",
]


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
@pytest.mark.parametrize("name", RING_FILES)
def test_ring_file_is_ignored(name):
    r = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", f"ringlink/{name}"],
        cwd=REPO,
    )
    if r.returncode == 128:
        pytest.skip("not a git checkout")
    assert r.returncode == 0, f"ringlink/{name} is not in .gitignore"


def test_ring_sources_are_not_ignored():
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    r = subprocess.run(
        ["git", "check-ignore", "--no-index", "ringlink/sync_ring.py",
         "ringlink/decode_events.py"],
        cwd=REPO, capture_output=True, text=True,
    )
    if r.returncode == 128:
        pytest.skip("not a git checkout")
    assert r.stdout == ""
