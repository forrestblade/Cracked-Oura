"""Interpreter and pid helpers (backend/src/pyexe.py, ringlink/pyexe.py)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import pyexe as ring_pyexe
from backend.src import pyexe as backend_pyexe

REPO = Path(__file__).resolve().parents[1]
MODULES = [backend_pyexe, ring_pyexe]


def make(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    return path


@pytest.fixture(params=MODULES, ids=["backend", "ringlink"])
def mod(request):
    return request.param


def test_env_override_wins(mod, tmp_path):
    make(tmp_path / "venv" / "bin" / "python")
    got = mod.venv_python(tmp_path / "venv", "X_PY",
                          environ={"X_PY": "/opt/py/bin/python3"}, platform="darwin")
    assert got == Path("/opt/py/bin/python3")


def test_empty_env_override_is_ignored(mod, tmp_path):
    exe = make(tmp_path / "venv" / "bin" / "python")
    got = mod.venv_python(tmp_path / "venv", "X_PY", environ={"X_PY": ""},
                          platform="linux")
    assert got == exe


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_posix_uses_bin_python(mod, tmp_path, platform):
    exe = make(tmp_path / "venv" / "bin" / "python")
    make(tmp_path / "venv" / "Scripts" / "python.exe")
    assert mod.venv_python(tmp_path / "venv", "X_PY", environ={},
                           platform=platform) == exe


def test_windows_uses_scripts_python_exe(mod, tmp_path):
    exe = make(tmp_path / "venv" / "Scripts" / "python.exe")
    make(tmp_path / "venv" / "bin" / "python")
    assert mod.venv_python(tmp_path / "venv", "X_PY", environ={},
                           platform="win32") == exe


@pytest.mark.parametrize("platform,layout", [
    ("darwin", ("Scripts", "python.exe")),  # only a Windows venv present
    ("win32", ("bin", "python")),           # only a POSIX venv present
    ("linux", None),                        # no venv at all
])
def test_falls_back_to_running_interpreter(mod, tmp_path, platform, layout):
    if layout:
        make(tmp_path.joinpath("venv", *layout))
    assert mod.venv_python(tmp_path / "venv", "X_PY", environ={},
                           platform=platform) == Path(sys.executable)


def test_no_env_var_name_skips_override(mod, tmp_path):
    exe = make(tmp_path / "venv" / "bin" / "python")
    assert mod.venv_python(tmp_path / "venv", environ={"X_PY": "/nope"},
                           platform="linux") == exe


def test_frozen_build_does_not_fall_back(mod, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert mod.venv_python(tmp_path / "venv", "X_PY", environ={},
                           platform="linux") is None


def test_no_fallback_returns_none_without_venv(mod, tmp_path):
    assert mod.venv_python(tmp_path / "venv", "X_PY", environ={},
                           platform="linux", fallback=False) is None


def test_no_fallback_still_uses_venv_and_override(mod, tmp_path):
    exe = make(tmp_path / "venv" / "bin" / "python")
    assert mod.venv_python(tmp_path / "venv", "X_PY", environ={},
                           platform="linux", fallback=False) == exe
    assert mod.venv_python(tmp_path / "none", "X_PY",
                           environ={"X_PY": "/opt/py"}, platform="linux",
                           fallback=False) == Path("/opt/py")


def test_pid_alive_own_process(mod):
    assert mod.pid_alive(os.getpid()) is True


def test_pid_alive_exited_process(mod):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert mod.pid_alive(p.pid) is False


def test_pid_alive_rejects_nonpositive(mod):
    assert mod.pid_alive(0) is False
    assert mod.pid_alive(-1) is False


def test_copies_stay_in_step():
    def body(p):
        s = p.read_text()
        return s[s.index("def venv_python"):]
    assert body(REPO / "backend/src/pyexe.py") == body(REPO / "ringlink/pyexe.py")
