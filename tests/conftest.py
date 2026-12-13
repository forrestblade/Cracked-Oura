"""Shared helpers for the test suite.

Everything here builds synthetic data: no ring, dongle or personal export is
needed. Frames use the inner-TLV layout from ringlink/openring/framing.py:
<type:1><len:1><ring_time:u32 LE><payload>.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


def inner_record(type_byte: int, ring_time: int, payload: bytes) -> bytes:
    body = ring_time.to_bytes(4, "little") + payload
    return bytes([type_byte, len(body)]) + body


def time_sync_payload(unix_s: int, token: int = 0x00) -> bytes:
    """0x42 TimeSyncInd: <token><unix_s // 256 as u24 LE><5 const bytes>."""
    counter = unix_s // 256
    return bytes([token]) + counter.to_bytes(3, "little") + bytes(5)


def sleep_period_payload(hr_bpm: float, breath: float, breath_v: float,
                         motion: int, state: int) -> bytes:
    """0x6a SleepPeriodInfo (10 bytes), inverse of decode_sleep_period_info_2."""
    return bytes([
        int(hr_bpm * 2), 0, 0, 0,
        int(breath * 8), int(breath_v * 8),
        motion, state, 0, 0,
    ])


def write_events(path: Path, rows: list[tuple[float, bytes]]) -> Path:
    """rows: (host receive time in unix seconds, raw notification bytes)."""
    with path.open("w") as f:
        for ts, raw in rows:
            f.write(json.dumps({"ts": ts, "raw": raw.hex()}) + "\n")
    return path


@pytest.fixture
def ring_analysis_tmp(tmp_path, monkeypatch):
    """ring_analysis with profile.json / baselines.json redirected to tmp."""
    import ring_analysis

    monkeypatch.setattr(ring_analysis, "PROFILE_FILE", tmp_path / "profile.json")
    monkeypatch.setattr(ring_analysis, "BASELINES_FILE", tmp_path / "baselines.json")
    return ring_analysis
