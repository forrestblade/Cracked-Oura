"""The one-shot sync lock, shared by the backend and ringlink/sync_ring.py.

A sync run holds an OS file lock on ringlink/LOCK_FILE_NAME for its whole
run: flock() on macOS and Linux, msvcrt.locking() on Windows. The OS drops
the lock when the process that holds it exits, whether it finished,
crashed or was killed, so a lock can never go stale and nothing has to
guess a run's age or break another run's lock. Two runs that start at the
same instant cannot both get it.

The backend asks with lock_held(), which takes the lock for an instant and
gives it back; sync_ring.py retries for a moment so that probe never makes
a real run skip.

Stdlib only: sync_ring.py imports this from ringlink's own venv.
"""
from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

# The lock file in ringlink/. Older versions used a directory named
# ".sync.lock" with an age limit; a leftover one is ignored.
LOCK_FILE_NAME = ".sync.flock"

# Written by sync_ring.py when a run skips, read by GET /api/ring/status.
SKIP_FILE_NAME = "sync_skip.json"

# What a non-blocking lock call raises when another process holds the
# lock: EWOULDBLOCK/EAGAIN from flock(), EACCES or EDEADLOCK from
# msvcrt.locking() with LK_NBLCK.
_BUSY = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES,
         getattr(errno, "EDEADLOCK", errno.EDEADLK), errno.EDEADLK}


def _lock_fd(fd: int) -> bool:
    """Lock fd without waiting. False when another process holds it."""
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # byte 0; may lie past EOF
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        if e.errno in _BUSY:
            return False
        raise
    return True


def try_lock(path: Path) -> int | None:
    """Take the lock on `path` (created if missing) without waiting.

    Returns the open descriptor that holds it, to pass to release(), or
    None when another process holds it. The descriptor is not inherited
    by child processes (PEP 446), so a helper the run starts cannot keep
    the lock alive after the run is gone."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if _lock_fd(fd):
            return fd
    except BaseException:
        os.close(fd)
        raise
    os.close(fd)
    return None


def release(fd: int) -> None:
    """Give the lock back and close its descriptor. The lock file stays:
    removing it could let a run lock a file that is no longer the one the
    next run opens."""
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def lock_held(path: Path) -> bool:
    """True while a running sync holds the lock on `path`.

    Takes the lock for an instant when it is free; never creates the file."""
    try:
        fd = os.open(path, os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        if not _lock_fd(fd):
            return True
    except BaseException:
        os.close(fd)
        raise
    release(fd)
    return False
