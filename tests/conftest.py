"""Shared helpers for the test suite.

Everything here builds synthetic data: no ring, dongle or personal export is
needed. Frames use the inner-TLV layout from ringlink/openring/framing.py:
<type:1><len:1><ring_time:u32 LE><payload>.
"""
from __future__ import annotations

import functools
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from backend.src import paths as _paths

# --- No test may reach the real data folder ---------------------------------
# backend.src.database and the config manager fix their paths when they are
# first imported, so a test that sets CRACKED_OURA_DATA_DIR later does not
# move them: its writes still land in the user's real database. The variable
# is set here instead, for the whole session, before any test module imports
# the backend. On top of that, paths.user_data_dir() and get_user_data_dir()
# are wrapped so that a test resolving the real folder (say by unsetting the
# variable without faking the home folder) fails, before anything is written.


def _real_data_dirs() -> list[Path]:
    """Every folder the app would use outside tests, from the real home and
    environment as they are when the session starts."""
    home = Path.home()
    dirs = [home / "Library" / "Application Support" / _paths.APP_NAME,
            home / ".local" / "share" / _paths.APP_NAME,
            home / "AppData" / "Roaming" / _paths.APP_NAME,
            home / ".cracked_oura"]  # get_user_data_dir()'s fallback
    if os.getenv("APPDATA"):
        dirs.append(Path(os.environ["APPDATA"]) / _paths.APP_NAME)
    if os.getenv(_paths.DATA_DIR_ENV):
        dirs.append(Path(os.environ[_paths.DATA_DIR_ENV]))
    return [d.resolve() for d in dirs]


# Kept on the paths module so that a second import of this file shares them.
REAL_DATA_DIRS: list[Path] = vars(_paths).setdefault("_test_real_dirs", [])
# Real folders some test resolved; the autouse fixture below fails that test.
REAL_DIR_HITS: list[Path] = vars(_paths).setdefault("_test_real_dir_hits", [])


def _refuse_real(path: Path) -> Path:
    p = Path(path).resolve()
    if any(p == d or d in p.parents for d in REAL_DATA_DIRS):
        REAL_DIR_HITS.append(p)
        raise RuntimeError(f"a test resolved the real data folder {p}")
    return path


def _guard_data_dir() -> Path:
    """Runs once per session (this module can be imported twice: by pytest
    and by tests that do `from conftest import ...`)."""
    done = getattr(_paths, "_test_session_dir", None)
    if done:
        return done
    REAL_DATA_DIRS[:] = _real_data_dirs()
    session_dir = Path(tempfile.mkdtemp(prefix="cracked_oura_tests_"))
    os.environ[_paths.DATA_DIR_ENV] = str(session_dir)
    for name in ("user_data_dir", "get_user_data_dir"):
        real = getattr(_paths, name)

        @functools.wraps(real)
        def guarded(_real=real):
            return _refuse_real(_real())

        setattr(_paths, name, guarded)
    setattr(_paths, "_test_session_dir", session_dir)
    return session_dir


SESSION_DATA_DIR = _guard_data_dir()


def pytest_unconfigure(config):
    shutil.rmtree(SESSION_DATA_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_real_data_dir():
    REAL_DIR_HITS.clear()
    yield
    if REAL_DIR_HITS:
        hits = ", ".join(str(p) for p in REAL_DIR_HITS)
        pytest.fail(f"this test resolved the real data folder: {hits}")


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
