"""ringlink/private_file.py and its use for the ring's key files."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from private_file import write_private

REPO = Path(__file__).resolve().parents[1]
posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX modes only")


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@posix_only
def test_new_file_is_owner_only(tmp_path):
    key = tmp_path / "oura_key.hex"
    old = os.umask(0o022)
    try:
        write_private(key, "00112233\n")
    finally:
        os.umask(old)
    assert key.read_text() == "00112233\n"
    assert mode(key) == 0o600
    assert not (tmp_path / "oura_key.tmp").exists()


@posix_only
def test_overwrite_tightens_a_loose_file_and_leftover_tmp(tmp_path):
    bond = tmp_path / "ring_bond.json"
    bond.write_text("old")
    bond.chmod(0o644)
    tmp = tmp_path / "ring_bond.tmp"
    tmp.write_text("stale")
    tmp.chmod(0o666)
    write_private(bond, '{"ltk": []}\n')
    assert bond.read_text() == '{"ltk": []}\n'
    assert mode(bond) == 0o600
    assert not tmp.exists()


def test_oura_ring_writes_its_keys_privately():
    # oura_ring.py needs pc-ble-driver-py (Python <= 3.10) to import, so
    # check its source instead: both secret files go through write_private.
    src = (REPO / "ringlink" / "oura_ring.py").read_text(encoding="utf-8")
    assert "write_private(KEY_FILE," in src
    assert "write_private(BOND_FILE," in src
    assert "KEY_FILE.write_text" not in src
    assert "BOND_FILE.write_text" not in src
