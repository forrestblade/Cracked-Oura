"""backend/src/ingestion: dates and times are parsed a column at a time.

pd.to_datetime per value (with format guessing for every day string) made
3,700 days of Sleep take about 4.4 s to import on the dev Mac; a column at
a time it took about 1.2 s. The column helpers must
give exactly what the per-value parsers give, including each value's own
UTC offset across a DST change, quotes, blanks and values that do not
parse."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from backend.src import models
from backend.src.ingestion.base import IngestionBase
from backend.src.ingestion.manager import OuraParser

DATES = [
    "2026-01-02", '"2026-01-03"', "", None, float("nan"), date(2026, 1, 4),
    "2026-03-08T23:30:00-05:00", "2026-03-08T01:00:00", "01/02/2026",
    "nonsense", "2026-02-30", "2026-1-5", " ", "null",
]

DATETIMES = [
    "2026-03-07T10:00:00.000-06:00", "2026-03-08T10:00:00.000-05:00",
    "2026-03-08T10:00:00-05:00", "2026-01-02T03:04:05.123+02:00",
    "2026-01-02T03:04:05+0200", "2026-01-02T03:04:05Z",
    "2026-01-02T03:04:05", "2026-01-02 03:04:05", "2026-01-02",
    '"2026-01-02T03:04:05"', "", None, float("nan"), "nonsense",
    "2026-13-01T00:00:00", "not a time-05:00", "2026-01-02T25:00:00+01:00",
    "2026-01-02T03:04:05+02",  # hour-only offset: lands among the naive values
    datetime(2026, 1, 2, 3, 4, 5), pd.Timestamp("2026-01-02T03:04:05-05:00"),
    datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-6))),
]


@pytest.fixture
def base():
    return IngestionBase(None)


def same(a, b):
    """Equal and, for datetimes, the same UTC offset (aware == naive is
    False, but two aware values in different offsets compare equal)."""
    if a is None or b is None:
        return a is b
    return type(a) is type(b) and a == b and getattr(a, "tzinfo", None) == getattr(b, "tzinfo", None)


def test_date_column_matches_the_per_value_parser(base):
    df = pd.DataFrame({"day": pd.Series(DATES, dtype=object)})
    got = base._date_values(df, "day")
    want = [base._parse_date(v) for v in DATES]
    assert len(got) == len(want)
    for v, g, w in zip(DATES, got, want):
        assert same(g, w), (v, g, w)


def test_datetime_column_matches_the_per_value_parser(base):
    df = pd.DataFrame({"ts": pd.Series(DATETIMES, dtype=object)})
    got = base._datetime_values(df, "ts")
    want = [base._parse_datetime(v) for v in DATETIMES]
    assert len(got) == len(want)
    for v, g, w in zip(DATETIMES, got, want):
        assert same(g, w), (v, g, w)
        if w is not None:
            assert g.isoformat() == w.isoformat()


def test_a_missing_column_gives_none_per_row(base):
    df = pd.DataFrame({"x": [1, 2]})
    assert base._date_values(df, "day") == [None, None]
    assert base._datetime_values(df, "ts") == [None, None]


def test_column_order_follows_the_rows_not_the_index(base):
    df = pd.DataFrame({"day": ["2026-01-03", "x", "2026-01-01"]}, index=[7, 2, 5])
    assert base._date_values(df, "day") == [date(2026, 1, 3), None, date(2026, 1, 1)]


N = 300


def history(tmp_path):
    start = date(2016, 1, 1)
    days = [(start + timedelta(days=i)).isoformat() for i in range(N)]
    files = {
        "dailysleep.csv": ["id;day;score"] + [f"S{i};{d};70" for i, d in enumerate(days)],
        "dailyreadiness.csv": ["id;day;score"] + [f"R{i};{d};70" for i, d in enumerate(days)],
        "dailyactivity.csv": ["id;day;score"] + [f"A{i};{d};70" for i, d in enumerate(days)],
        "dailyresilience.csv": ["id;day;level"] + [f"L{i};{d};solid" for i, d in enumerate(days)],
        "dailycardiovascularage.csv": ["id;day;vascular_age"]
        + [f"C{i};{d};40" for i, d in enumerate(days)],
        "sleepmodel.csv": ["id;day;bedtime_start;bedtime_end"]
        + [f"M{i};{d};{d}T23:00:00-05:00;{d}T23:30:00-06:00" for i, d in enumerate(days)],
        "workout.csv": ["id;day;start_datetime;end_datetime"]
        + [f"W{i};{d};{d}T07:00:00-05:00;{d}T08:00:00-05:00" for i, d in enumerate(days)],
        "session.csv": ["id;day;start_datetime;end_datetime"]
        + [f"E{i};{d};{d}T07:00:00-05:00;{d}T08:00:00-05:00" for i, d in enumerate(days)],
        "heartrate.csv": ["timestamp;bpm;source"]
        + [f"{d}T01:00:00{'-05:00' if i % 2 else '-06:00'};60;rest" for i, d in enumerate(days)],
        "temperature.csv": ["timestamp;skin_temp"] + [f"{d}T01:00:00Z;93.0" for d in days],
        "ringbatterylevel.csv": ["timestamp;level;charging;in_charger"]
        + [f"{d}T08:00:00+01:00;80;0;0" for d in days],
        "enhancedtag.csv": ["id;start_time;end_time;tag_type_code"]
        + [f"G{i};{d}T20:00:00;{d}T21:00:00;coffee" for i, d in enumerate(days)],
        "daytimestress.csv": ["timestamp;stress_value;recovery_value"]
        + [f"{d}T10:00:00.000-05:00;20;1" for d in days],
    }
    for name, lines in files.items():
        (tmp_path / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_an_import_parses_dates_per_column_not_per_row(tmp_path, monkeypatch):
    """Every processor called pd.to_datetime once per value: 300 days of
    each file made thousands of calls. A column costs a few calls."""
    history(tmp_path)
    calls = []
    real = pd.to_datetime

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(pd, "to_datetime", counting)
    engine = create_engine("sqlite://")
    models.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        OuraParser(session).parse_directory(str(tmp_path))
        for model in (models.Sleep, models.Readiness, models.Activity, models.Resilience,
                      models.CardiovascularAge, models.SleepSession, models.Workout,
                      models.Meditation, models.HeartRate, models.Temperature,
                      models.RingBattery, models.Tag):
            assert session.scalar(select(func.count()).select_from(model)) == N, model
        assert all(a.stress for a in session.execute(select(models.Activity)).scalars())
    finally:
        session.close()
    # One or two calls per date column, a few per offset group; never per row.
    assert len(calls) < 60, len(calls)
