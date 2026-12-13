"""backend/src/claude_auth.py: where the OAuth token file goes. Uses fake
token values only; the real data folder is never touched."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from backend.src import claude_auth, paths

FAKE = {"access_token": "fake-access", "refresh_token": "fake-refresh",
        "expires_in": 3600}


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(paths.Path, "home", classmethod(lambda cls: h))
    return h


def test_token_file_follows_the_fallback_data_folder(monkeypatch, tmp_path, home):
    """When the data folder cannot be made, get_user_data_dir() falls back to
    ~/.cracked_oura; the token file has to go there too."""
    blocker = tmp_path / "file"
    blocker.write_text("")
    blocked = blocker / "data"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(blocked))
    # The module as it is right after import with that setting.
    monkeypatch.setattr(claude_auth, "TOKEN_FILE",
                        blocked / "claude_oauth.json", raising=False)

    claude_auth._save_tokens(FAKE)
    token_file = home / ".cracked_oura" / "claude_oauth.json"
    assert token_file.is_file()
    assert json.loads(token_file.read_text())["access_token"] == "fake-access"
    assert claude_auth.status()["connected"] is True
    claude_auth.logout()
    assert not token_file.exists()
    assert claude_auth.status() == {"connected": False}


def test_token_file_in_the_data_folder(monkeypatch, tmp_path):
    data = tmp_path / "data"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(data))
    monkeypatch.setattr(claude_auth, "TOKEN_FILE",
                        data / "claude_oauth.json", raising=False)
    claude_auth._save_tokens(FAKE)
    assert sorted(p.name for p in data.iterdir()) == ["claude_oauth.json"]
    assert claude_auth.get_access_token() == "fake-access"


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
@pytest.mark.xfail(strict=True, reason="token file is written with the umask's mode")
def test_token_file_readable_by_owner_only(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    old = os.umask(0o022)
    try:
        claude_auth._save_tokens(FAKE)
    finally:
        os.umask(old)
    mode = claude_auth.token_file().stat().st_mode & 0o777
    assert mode == 0o600
