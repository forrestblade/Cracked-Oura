"""sync_ring checks the daemon pid on any OS."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import sync_ring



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
