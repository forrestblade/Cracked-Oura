"""Write a file only its owner can read (0600 on macOS and Linux).

For the ring's auth key (oura_key.hex) and bond keys (ring_bond.json): with
either one, someone else on the machine could talk to the ring. Stdlib only.
"""
from __future__ import annotations

import os
from pathlib import Path


def write_private(path: Path, text: str) -> None:
    """Write `text` to `path` through a temporary file, mode 0600.

    The temporary file is created 0600 and chmod-ed again in case an older
    one with a looser mode was left behind, then moved over `path` in one
    step, so `path` is never readable by others, not even for a moment.
    On Windows the mode bits do little; the file sits in the user's folder.
    """
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
