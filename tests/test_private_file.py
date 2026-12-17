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


@posix_only
def test_key_never_lands_in_a_loose_leftover_tmp(tmp_path, monkeypatch):
    # A stale .tmp with mode 0666 is left behind. The key must not be written
    # into a file others can read, not even before a later chmod.
    import private_file

    key = tmp_path / "oura_key.hex"
    tmp = tmp_path / "oura_key.tmp"
    tmp.write_text("stale")
    tmp.chmod(0o666)
    modes_at_write = []
    real_fdopen = os.fdopen

    def spying_fdopen(fd, *args, **kwargs):
        modes_at_write.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return real_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(private_file.os, "fdopen", spying_fdopen)
    write_private(key, "00112233\n")
    assert modes_at_write == [0o600]
    assert key.read_text() == "00112233\n"
    assert mode(key) == 0o600


def test_overwrite_with_a_leftover_tmp_on_any_os(tmp_path):
    # No modes here, so this also runs on Windows (CI): the leftover .tmp
    # is removed, the O_EXCL create succeeds and os.replace overwrites the
    # existing file.
    key = tmp_path / "oura_key.hex"
    key.write_text("old\n")
    (tmp_path / "oura_key.tmp").write_text("stale")
    write_private(key, "00112233\n")
    assert key.read_text() == "00112233\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["oura_key.hex"]


@posix_only
def test_leftover_tmp_symlink_is_not_followed(tmp_path):
    # If the .tmp name is a symlink, the key must not be written through it.
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("untouched")
    elsewhere.chmod(0o644)
    key = tmp_path / "oura_key.hex"
    (tmp_path / "oura_key.tmp").symlink_to(elsewhere)
    write_private(key, "00112233\n")
    assert elsewhere.read_text() == "untouched"
    assert key.read_text() == "00112233\n"
    assert not key.is_symlink()
    assert mode(key) == 0o600


def test_oura_ring_writes_its_keys_privately():
    # oura_ring.py needs pc-ble-driver-py (Python <= 3.10) to import, so
    # check its source instead: both secret files go through write_private.
    src = (REPO / "ringlink" / "oura_ring.py").read_text(encoding="utf-8")
    assert "write_private(KEY_FILE," in src
    assert "write_private(BOND_FILE," in src
    assert "KEY_FILE.write_text" not in src
    assert "BOND_FILE.write_text" not in src
