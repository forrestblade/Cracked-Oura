"""backend/src/claude_auth.py: where the OAuth token file goes. Uses fake
token values only; the real data folder is never touched."""
from __future__ import annotations

import json
import os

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
def test_token_file_readable_by_owner_only(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    old = os.umask(0o022)
    try:
        claude_auth._save_tokens(FAKE)
    finally:
        os.umask(old)
    mode = claude_auth.token_file().stat().st_mode & 0o777
    assert mode == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_old_loose_token_file_is_tightened(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    f = claude_auth.token_file()
    f.write_text(json.dumps({"access_token": "fake-access"}))
    f.chmod(0o644)
    assert claude_auth.secure_token_file() is True
    assert f.stat().st_mode & 0o777 == 0o600
    assert json.loads(f.read_text())["access_token"] == "fake-access"
    assert claude_auth.secure_token_file() is False


def test_secure_token_file_without_tokens(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    assert claude_auth.secure_token_file() is False
    assert not claude_auth.token_file().exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_backend_start_tightens_token_file(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from backend.src.api import main

    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    f = claude_auth.token_file()
    f.write_text("{}")
    f.chmod(0o664)
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr(main.config_manager, "ensure", lambda: None)
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    with TestClient(main.app):
        pass
    assert f.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_failed_chmod_on_token_file_warns(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    f = claude_auth.token_file()
    f.write_text("{}")
    f.chmod(0o644)

    def refuse(path, mode, **kw):
        raise PermissionError(1, "Operation not permitted", str(path))

    monkeypatch.setattr(claude_auth.os, "chmod", refuse)
    with caplog.at_level("WARNING", logger="ClaudeAuth"):
        assert claude_auth.secure_token_file() is False
    assert "readable by others" in caplog.text
    assert "Operation not permitted" in caplog.text


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_backend_starts_when_token_chmod_fails(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from backend.src.api import main

    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    f = claude_auth.token_file()
    f.write_text("{}")
    f.chmod(0o644)

    def refuse(path, mode, **kw):
        raise PermissionError(1, "Operation not permitted", str(path))

    monkeypatch.setattr(claude_auth.os, "chmod", refuse)
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr(main.config_manager, "ensure", lambda: None)
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    with TestClient(main.app) as client:
        assert client.get("/api/claude/auth/status",
                          headers={"host": "localhost:8000"}).status_code == 200
