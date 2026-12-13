"""Write a file only its owner can read (0600 on macOS and Linux).

For the ring's auth key (oura_key.hex) and bond keys (ring_bond.json): with
either one, someone else on the machine could talk to the ring. Stdlib only.
"""
from __future__ import annotations

import os
from pathlib import Path


def write_private(path: Path, text: str) -> None:
    """Write `text` to `path` through a temporary file, mode 0600.

    Any leftover temporary file (or a symlink with its name) is removed first
    and a fresh one is created with O_EXCL and mode 0600, so the text is only
    ever written into a file no one else can read and never through a link.
    It is then moved over `path` in one step, so `path` is never readable by
    others, not even for a moment.
    On Windows the mode bits do little; the file sits in the user's folder.
    """
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
