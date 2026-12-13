"""Interpreter and process helpers that work on Windows, macOS and Linux.

Kept stdlib-only and in step with ringlink/pyexe.py (ringlink runs in its
own venv and cannot import the backend, a frozen backend cannot import
ringlink). The callers used to hard-code Windows venv layouts
(`<venv>/Scripts/python.exe`) and a Windows-only process check.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping


def venv_python(venv_dir: Path, env_var: str | None = None, *,
                environ: Mapping[str, str] | None = None,
                platform: str | None = None,
                fallback: bool = True) -> Path | None:
    """Pick the Python interpreter for a helper process.

    Order: the `env_var` override if it is set, then the venv's own
    interpreter for this OS (Scripts/python.exe on Windows, bin/python
    elsewhere) if it exists, then the interpreter running this code. A frozen
    (PyInstaller) build has no usable sys.executable for scripts, so there
    the last step is skipped and None means "no interpreter found".
    With fallback=False the last step is always skipped, for callers that
    need packages only the venv has (BLE driver, pandas): the running
    interpreter would start the script and then fail.
    """
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    if env_var and environ.get(env_var):
        return Path(environ[env_var])
    venv_dir = Path(venv_dir)
    if platform == "win32":
        candidate = venv_dir / "Scripts" / "python.exe"
    else:
        candidate = venv_dir / "bin" / "python"
    if candidate.exists():
        return candidate
    if not fallback:
        return None
    if getattr(sys, "frozen", False) or not sys.executable:
        return None
    return Path(sys.executable)


def pid_alive(pid: int, *, platform: str | None = None) -> bool:
    """True if a process with this pid exists (Windows and POSIX)."""
    platform = sys.platform if platform is None else platform
    if pid <= 0:
        return False
    if platform == "win32":
        try:
            import ctypes

            # ctypes.windll only exists on Windows; getattr keeps type
            # checkers on other platforms quiet.
            kernel32 = getattr(ctypes, "windll").kernel32
            # PROCESS_QUERY_LIMITED_INFORMATION
            h = kernel32.OpenProcess(0x1000, False, pid)
            if h:
                kernel32.CloseHandle(h)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by another user
    except OSError:
        return False
    return True
