"""backend/src/paths.py and config.py: where app data goes and how the
config files are created, merged and updated."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from backend.src import paths
from backend.src.config import ConfigManager


@pytest.fixture
def no_override(monkeypatch):
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(paths.Path, "home", classmethod(lambda cls: h))
    return h


# --- user_data_dir -----------------------------------------------------------

def test_env_override_wins(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "x"))
    assert paths.user_data_dir() == tmp_path / "x"


@pytest.mark.parametrize("platform, parts", [
    ("darwin", ("Library", "Application Support", "CrackedOura")),
    ("linux", (".local", "share", "CrackedOura")),
])
def test_posix_locations(no_override, home, monkeypatch, platform, parts):
    monkeypatch.setattr(paths.sys, "platform", platform)
    assert paths.user_data_dir() == home.joinpath(*parts)


def test_windows_uses_appdata(no_override, monkeypatch, tmp_path):
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert paths.user_data_dir() == tmp_path / "Roaming" / "CrackedOura"


@pytest.mark.parametrize("appdata", [None, ""])
def test_windows_without_appdata_uses_roaming_under_home(
        no_override, home, monkeypatch, appdata):
    # %APPDATA% is normally %USERPROFILE%\AppData\Roaming; when it is unset
    # or empty (stripped environments, some services) use that same folder.
    monkeypatch.setattr(paths.sys, "platform", "win32")
    if appdata is None:
        monkeypatch.delenv("APPDATA", raising=False)
    else:
        monkeypatch.setenv("APPDATA", appdata)
    assert paths.user_data_dir() == home / "AppData" / "Roaming" / "CrackedOura"


def test_user_data_dir_creates_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    paths.user_data_dir()
    assert not (tmp_path / "data").exists()


def test_get_user_data_dir_creates_it(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "a" / "b"))
    assert paths.get_user_data_dir().is_dir()


def test_get_user_data_dir_falls_back_when_unwritable(monkeypatch, tmp_path, home):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(blocker / "data"))
    got = paths.get_user_data_dir()
    assert got == home / ".cracked_oura" and got.is_dir()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_new_data_dir_is_owner_only(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "a" / "data"))
    old = os.umask(0o022)
    try:
        got = paths.get_user_data_dir()
    finally:
        os.umask(old)
    assert got.stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_existing_default_data_dir_is_tightened(no_override, home, monkeypatch):
    monkeypatch.setattr(paths.sys, "platform", "linux")
    data = home / ".local" / "share" / paths.APP_NAME
    data.mkdir(parents=True)
    data.chmod(0o755)
    assert paths.get_user_data_dir() == data
    assert data.stat().st_mode & 0o777 == 0o700


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_existing_override_dir_keeps_its_mode(monkeypatch, tmp_path):
    data = tmp_path / "shared"
    data.mkdir()
    data.chmod(0o755)
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(data))
    paths.get_user_data_dir()
    assert data.stat().st_mode & 0o777 == 0o755


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_fallback_data_dir_is_owner_only(monkeypatch, tmp_path, home):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(blocker / "data"))
    got = paths.get_user_data_dir()
    assert got.stat().st_mode & 0o777 == 0o700


# --- ConfigManager -----------------------------------------------------------

@pytest.fixture
def cm(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data"))
    return ConfigManager()


def read(path):
    return json.loads(Path(path).read_text())


def test_constructor_writes_nothing(cm, tmp_path):
    assert not (tmp_path / "data").exists()


def test_first_read_creates_defaults(cm):
    conf = cm.get_config()
    assert conf["schedule_time"] == "11:00" and conf["status"] == "Idle"
    assert conf["dashboard"] == {"dashboards": [], "activeDashboardId": None}
    assert read(cm.config_path)["is_active"] is True


def test_existing_files_are_not_overwritten(cm):
    Path(cm.data_dir).mkdir(parents=True)
    Path(cm.config_path).write_text(json.dumps({"email": "a@b.c"}))
    assert cm.get_config()["email"] == "a@b.c"
    assert "schedule_time" not in read(cm.config_path)


def test_update_routes_dashboard_to_its_own_file(cm):
    cm.update_config(dashboard={"dashboards": [1]}, claude_model="m", email=None)
    assert read(cm.dashboard_path) == {"dashboard": {"dashboards": [1]}}
    main = read(cm.config_path)
    assert main["claude_model"] == "m"
    assert main["email"] == ""  # None values are skipped, not written


def test_update_status(cm):
    cm.update_status("Running", message="hi")
    conf = cm.get_config()
    assert conf["status"] == "Running" and conf["message"] == "hi"


@pytest.mark.parametrize("content", ["", "   ", "{broken"])
def test_corrupt_config_reads_as_empty(cm, content):
    cm.ensure()
    Path(cm.config_path).write_text(content)
    conf = cm.get_config()
    assert "schedule_time" not in conf and "dashboard" in conf


def test_saves_leave_no_temp_files(cm):
    for i in range(3):
        cm.update_config(n=i)
    assert sorted(p.name for p in Path(cm.data_dir).iterdir()) == [
        "oura_config.json", "oura_dashboard.json"]
    assert read(cm.config_path)["n"] == 2


# --- database path follows the data folder ----------------------------------

def test_init_db_follows_the_fallback_data_folder(monkeypatch, tmp_path, home):
    """When the data folder cannot be made, get_user_data_dir() falls back to
    ~/.cracked_oura; the database has to go there too, or startup fails."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.src import database

    monkeypatch.setenv("HOME", str(home))  # the crash report goes to ~/Documents
    blocker = tmp_path / "file"
    blocker.write_text("")
    blocked = blocker / "data"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(blocked))
    # The module as it is right after import with that setting.
    db_path = str(blocked / "oura_database.db")
    engine = create_engine(f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "BASE_DIR", blocked)
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.setattr(database, "DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine))

    try:
        database.init_db()
        fallback = home / ".cracked_oura"
        assert Path(database.DB_PATH) == fallback / "oura_database.db"
        assert Path(database.DB_PATH).is_file()
        s = database.SessionLocal()
        try:
            assert Path(s.get_bind().url.database) == Path(database.DB_PATH)
        finally:
            s.close()
    finally:
        database.engine.dispose()
        engine.dispose()


def test_config_follows_the_fallback_data_folder(monkeypatch, tmp_path, home):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(blocker / "data"))
    cm = ConfigManager()
    cm.update_config(email="a@b.c")
    fallback = home / ".cracked_oura"
    assert Path(cm.config_path) == fallback / "oura_config.json"
    assert read(cm.config_path)["email"] == "a@b.c"
    assert cm.get_config()["email"] == "a@b.c"


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_failed_chmod_keeps_the_data_dir(no_override, home, monkeypatch, caplog):
    """A folder that exists but cannot be narrowed (owned by another user, a
    read-only or non-POSIX mount) is still the data folder: moving to the
    fallback would hide the user's database. The log says why."""
    monkeypatch.setattr(paths.sys, "platform", "linux")
    data = home / ".local" / "share" / paths.APP_NAME
    data.mkdir(parents=True)
    data.chmod(0o755)

    def refuse(self, mode, **kw):
        raise PermissionError(1, "Operation not permitted", str(self))

    monkeypatch.setattr(paths.Path, "chmod", refuse)
    with caplog.at_level("WARNING", logger="Paths"):
        got = paths.get_user_data_dir()
    assert got == data
    assert not (home / ".cracked_oura").exists()
    assert "Could not make" in caplog.text and str(data) in caplog.text
    assert "Operation not permitted" in caplog.text
