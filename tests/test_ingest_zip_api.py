"""backend/src/api/routes.py: the uploaded export ZIP is a temp copy of the
user's health data and must not be left behind."""
from __future__ import annotations

import asyncio
import io
import tempfile

import pytest
from fastapi import HTTPException

from backend.src.api import routes


class Upload:
    def __init__(self, data: bytes):
        self.file = io.BytesIO(data)


@pytest.fixture
def temp_dir(tmp_path, monkeypatch):
    d = tmp_path / "tmp"
    d.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    return d


def fake_parser(monkeypatch, fail: bool, skipped=None):
    class Parser:
        def __init__(self, db):
            self.skipped = skipped or {}

        def parse_zip(self, path):
            if fail:
                raise ValueError("bad zip")

    monkeypatch.setattr(routes, "OuraParser", Parser)


def test_upload_removed_after_success(monkeypatch, temp_dir):
    fake_parser(monkeypatch, fail=False)
    assert asyncio.run(routes.ingest_zip(Upload(b"zip"), db=None)) == {
        "message": "Ingestion successful", "skipped_rows": {}}
    assert list(temp_dir.iterdir()) == []


def test_success_says_which_rows_were_left_out(monkeypatch, temp_dir):
    fake_parser(monkeypatch, fail=False, skipped={"heartrate.csv": 2})
    got = asyncio.run(routes.ingest_zip(Upload(b"zip"), db=None))
    assert got["skipped_rows"] == {"heartrate.csv": 2}


def test_upload_removed_after_failure(monkeypatch, temp_dir):
    fake_parser(monkeypatch, fail=True)
    with pytest.raises(HTTPException):
        asyncio.run(routes.ingest_zip(Upload(b"zip"), db=None))
    assert list(temp_dir.iterdir()) == []
