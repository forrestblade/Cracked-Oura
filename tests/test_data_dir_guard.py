"""No test may touch the real data folder (tests/conftest.py).

The backend's database and config manager fix their paths at import, so
only a session-wide CRACKED_OURA_DATA_DIR keeps them in a temp folder; and
a test that resolves the real folder anyway must fail, not write there.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.src import paths
from backend.src import config, database
from conftest import REAL_DATA_DIRS, REAL_DIR_HITS, SESSION_DATA_DIR


def inside(path, folder: Path) -> bool:
    p = Path(path).resolve()
    return p == folder.resolve() or folder.resolve() in p.parents


def test_the_session_data_folder_is_a_temp_folder():
    assert os.environ[paths.DATA_DIR_ENV] == str(SESSION_DATA_DIR)
    assert REAL_DATA_DIRS, "the guard knows no real folder to refuse"
    assert not any(inside(SESSION_DATA_DIR, d) or inside(d, SESSION_DATA_DIR)
                   for d in REAL_DATA_DIRS)


def test_the_backend_was_imported_pointing_at_it():
    # Both fix their paths at import: this is what a per-test setenv
    # cannot move, and what a foreign-Origin test once wrote through.
    assert inside(database.DB_PATH, SESSION_DATA_DIR)
    assert str(database.engine.url).endswith(
        str(Path(SESSION_DATA_DIR, "oura_database.db")))
    assert inside(config.config_manager.config_path, SESSION_DATA_DIR)
    assert inside(config.config_manager.dashboard_path, SESSION_DATA_DIR)


@pytest.mark.parametrize("resolve", ["user_data_dir", "get_user_data_dir"])
def test_resolving_the_real_folder_fails_the_test(resolve, monkeypatch):
    # Unsetting the variable without faking the home folder is the slip
    # the guard exists for: it must raise before anything is created.
    monkeypatch.delenv(paths.DATA_DIR_ENV)
    try:
        with pytest.raises(RuntimeError, match="real data folder"):
            getattr(paths, resolve)()
        assert REAL_DIR_HITS and all(
            any(inside(h, d) for d in REAL_DATA_DIRS) for h in REAL_DIR_HITS)
    finally:
        # Recorded hits fail the test at teardown; these were expected.
        REAL_DIR_HITS.clear()


def test_a_faked_home_is_not_refused(monkeypatch, tmp_path):
    monkeypatch.delenv(paths.DATA_DIR_ENV)
    monkeypatch.setattr(paths.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert inside(paths.user_data_dir(), tmp_path)
