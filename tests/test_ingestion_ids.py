"""The ids an import gives rows whose id is blank, written out.

A blank-id row gets an id made from its values (IngestionBase._row_id). A
row cut short is padded with None, which pandas 3 turns into NaN and older
pandas leaves as None; the two give different ids. Tables that match on id
then keep the old row and add the same row again under the new id on the
next import. These literals are what pandas 3 gives, so a change of pandas
major version (or of _row_id) goes red here instead of duplicating rows in
every existing database. Changing them needs an id migration."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.src import models
from backend.src.ingestion.manager import OuraParser


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    models.Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


FILES = {
    "workout.csv": (
        "id;day;activity;intensity;label\n"
        ";2026-01-01;running;easy;morning\n"   # blank id, every field given
        ";2026-01-02;cycling\n"                # blank id, cut short
    ),
    # Oura's right-aligned file: the missing start columns, id among them,
    # are padded with None.
    "dailyactivity.csv": "id;day;score;steps\n2026-01-03;80;9000\n",
}

WANT = {
    models.Workout: {
        "2026-01-01": "b90259a0-d744-5485-a809-f2c52390049d",
        "2026-01-02": "28211c44-fdad-514d-83f8-976e8b7c00e3",
    },
    models.Activity: {
        "2026-01-03": "baa804b3-21c5-59f5-a722-7e4d81dd9f2b",
    },
}


def test_blank_id_rows_keep_their_ids(session, tmp_path):
    for name, text in FILES.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    OuraParser(session).parse_directory(str(tmp_path))
    got = {model: {str(r.day): r.id for r in session.execute(select(model)).scalars()}
           for model in WANT}
    assert got == WANT
