"""backend/src/api/routes.py query_data: /api/query picks the date column
(day or timestamp) per model and applies the date filters to it."""
from __future__ import annotations

from datetime import date, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.src.api import routes
from backend.src.models import Base, HeartRate, Sleep


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add_all([
        Sleep(id="a", day=date(2026, 1, 1), score=70,
              contributors={"deep_sleep": 60}),
        Sleep(id="b", day=date(2026, 1, 2), score=80,
              contributors={"deep_sleep": 90}),
        HeartRate(timestamp=datetime(2026, 1, 1, 23, 0), bpm=55,
                  source="sleep"),
        HeartRate(timestamp=datetime(2026, 1, 2, 7, 30), bpm=62,
                  source="awake"),
    ])
    session.commit()
    yield session
    session.close()


def test_day_column(db):
    assert routes.query_data("sleep.score", None, None, db=db) == [
        {"date": date(2026, 1, 1), "value": 70},
        {"date": date(2026, 1, 2), "value": 80},
    ]


def test_day_column_filtered(db):
    out = routes.query_data("sleep.score", date(2026, 1, 2), None, db=db)
    assert out == [{"date": date(2026, 1, 2), "value": 80}]


def test_json_key(db):
    out = routes.query_data("sleep.contributors.deep_sleep", None, None, db=db)
    assert [r["value"] for r in out] == [60, 90]


def test_timestamp_column_filtered_by_whole_days(db):
    # The end date covers the whole day, so 07:30 on Jan 2 is included.
    out = routes.query_data("heart_rate.bpm", date(2026, 1, 2),
                            date(2026, 1, 2), db=db)
    assert out == [{"date": "2026-01-02T07:30:00", "value": 62}]


def test_unknown_domain_and_field(db):
    with pytest.raises(HTTPException) as e:
        routes.query_data("nope.score", None, None, db=db)
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        routes.query_data("sleep.nope", None, None, db=db)
    assert e.value.status_code == 400
