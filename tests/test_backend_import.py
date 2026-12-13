"""Importing the backend must not touch disk; starting it must set up the
data folder (database, config, log)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def run(code, env):
    base = {k: v for k, v in os.environ.items() if k != "CRACKED_OURA_DATA_DIR"}
    subprocess.run([sys.executable, "-c", code], cwd=REPO, env={**base, **env},
                   check=True, capture_output=True)


def test_import_creates_no_files(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    run("import backend.src.api.main", {"HOME": str(home), "APPDATA": str(home)})
    assert list(home.rglob("*")) == []


def test_startup_creates_the_data_folder(tmp_path):
    data = tmp_path / "data"
    run("from fastapi.testclient import TestClient\n"
        "import backend.src.api.main as m\n"
        "with TestClient(m.app, base_url='http://127.0.0.1:8000') as c:\n"
        "    assert c.get('/api/ring/status').status_code == 200\n",
        {"CRACKED_OURA_DATA_DIR": str(data)})
    assert {p.name for p in data.iterdir()} == {
        "backend_debug.log", "oura_config.json", "oura_dashboard.json",
        "oura_database.db"}
    assert "API Starting" in (data / "backend_debug.log").read_text()
