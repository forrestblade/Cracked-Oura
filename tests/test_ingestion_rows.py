"""The processors walk each file's rows without building a pandas Series per
row (iterrows was most of the import time), and see the same values iterrows
gave, so ids made from a row (IngestionBase._row_id) stay the same."""
from __future__ import annotations

import math
import random
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from backend.src import models
from backend.src.ingestion.base import IngestionBase
from backend.src.ingestion.manager import OuraParser


def same(a, b):
    """Equal as the processors see them: None and NaN are told apart."""
    if a is b:
        return True
    if any(v is None or v is pd.NA or v is pd.NaT for v in (a, b)):
        return False
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a):
        return math.isnan(b)
    return type(a) is type(b) and a == b


def check_rows(df):
    base = IngestionBase(None)
    got = list(base._rows(df))
    want = [row for _, row in df.iterrows()]
    assert len(got) == len(want)
    for g, w in zip(got, want):
        gl, wl = g.tolist(), w.tolist()
        assert len(gl) == len(wl) and all(map(same, gl, wl)), (gl, wl)
        for col in list(df.columns) + ["not_a_column"]:
            assert same(g.get(col), w.get(col)), (col, g.get(col), w.get(col))
        assert base._row_id(g) == base._row_id(w)


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_rows_match_iterrows_on_read_files(tmp_path):
    base = IngestionBase(None)
    files = {
        # blank ids, a short row padded with None, a whole column empty
        "workout.csv": "id;day;activity;label\n;2026-01-01;run;\nW;2026-01-02\n;;;\n",
        # a row one field short of the id: the reader makes its id
        "session.csv": "id;day;type\n2026-01-01;breathing\nS;2026-01-02;rest\n",
        # right-aligned rows padded with None at the start
        "dailyactivity.csv": "id;day;score\n2026-01-01;80\n2026-01-02;\n",
        "enhancedtag.csv": 'id;start_time;comment\n;2026-01-01T20:00:00;"a ""b"""\n',
    }
    for name, text in files.items():
        df = base._read_csv_robust(write(tmp_path / name, text))
        check_rows(df)


def test_rows_match_iterrows_on_merged_and_odd_frames():
    a = pd.DataFrame([["A", "2026-01-01", "70"], [None, "2026-01-02", None]],
                     columns=["id", "day", "score"])
    b = pd.DataFrame([["2026-01-02", "good"], ["2026-01-03", None]],
                     columns=["day", "day_summary"])
    check_rows(pd.merge(a, b, on="day", how="outer", suffixes=("", "_stress")))
    # numbers, an int and a float column (iterrows makes the int a float),
    # all-None rows, datetimes and pd.NA
    check_rows(pd.DataFrame({"level": [87, 88], "x": [1.5, None]}))
    check_rows(pd.DataFrame({"level": [87, 88], "charging": [0, 1]}))
    check_rows(pd.DataFrame([[None, None], [None, "a"]], columns=["id", "c"]))
    check_rows(pd.DataFrame({"t": [datetime(2026, 1, 1), None], "v": ["1", None]}))
    check_rows(pd.DataFrame({"t": [date(2026, 1, 1)], "v": [pd.NA]}, dtype=object))
    check_rows(pd.DataFrame(columns=["id", "day"]))


def test_rows_match_iterrows_on_random_object_frames():
    rng = random.Random(7)
    pool = ["", "a", "nan", "1", "2.5", None, float("nan"), pd.NA, 3, 4.0,
            np.float64(1.0), datetime(2026, 1, 1), date(2026, 1, 2)]
    for _ in range(200):
        n_cols = rng.randint(1, 5)
        data = [[rng.choice(pool) for _ in range(n_cols)] for _ in range(rng.randint(1, 6))]
        df = pd.DataFrame(data, columns=[f"c{i}" for i in range(n_cols)], dtype=object)
        check_rows(df)
        # and the same values after pandas has picked column types itself
        check_rows(pd.DataFrame(data, columns=[f"c{i}" for i in range(n_cols)]))


def test_rows_with_duplicate_column_names_match_iterrows():
    df = pd.DataFrame([["a", "b"]], columns=["x", "x"])
    got = list(IngestionBase(None)._rows(df))
    (_, want), = df.iterrows()
    assert got[0].tolist() == want.tolist()


EXPORT = {
    "dailysleep.csv": "id;contributors;day;score\n;\"{\"\"deep_sleep\"\": 80}\";2026-01-01;70\n"
                      "S2;;2026-01-02;\n",
    "sleeptime.csv": "id;day;optimal_bedtime;recommendation;status\n;2026-01-02;;;ok\n",
    "dailyspo2.csv": "id;day;spo2_percentage;breathing_disturbance_index\n"
                     ";2026-01-01;\"{\"\"average\"\": 97.5}\";3\n",
    "dailyreadiness.csv": "id;contributors;day;score;temperature_deviation\n;;2026-01-01;81;0.1\n",
    "dailystress.csv": "id;day;stress_high;recovery_high;day_summary\n;2026-01-01;10;20;normal\n",
    "dailyactivity.csv": "id;day;score;steps\n;2026-01-01;80;9000\nA2;2026-01-02;;\n",
    "dailyresilience.csv": "id;contributors;day;level\n"
                           ";\"{\"\"sleep_recovery\"\": 50}\";2026-01-01;solid\n",
    "daytimestress.csv": "timestamp;stress_value;recovery_value\n"
                         "2026-01-01T10:00:00+00:00;30;\n2026-01-03T10:00:00+00:00;;5\n",
    "sleepmodel.csv": "id;day;bedtime_start;bedtime_end;type;heart_rate;low_battery_alert\n"
                      ";2026-01-01;2026-01-01T23:00:00+00:00;2026-01-02T07:00:00+00:00;"
                      "long_sleep;[50, 52];0\n",
    "workout.csv": "id;day;start_datetime;end_datetime;activity;calories\n"
                   ";2026-01-01;2026-01-01T07:00:00+00:00;;run;300\n",
    "session.csv": "id;day;start_datetime;end_datetime;type;mood\n"
                   "2026-01-01;2026-01-01T07:00:00+00:00;;breathing;good\n",
    "heartrate.csv": "timestamp;bpm;source\n2026-01-01T00:00:00+00:00;55;rest\n"
                     "2026-01-01T00:05:00+00:00;56;\n",
    "temperature.csv": "timestamp;skin_temp\n2026-01-01T00:00:00+00:00;33.5\n",
    "ringconfiguration.csv": "id;firmware_version;size;color;hardware_type\n;2.9.1;9;;gen4\n",
    "enhancedtag.csv": "id;start_time;end_time;tag_type_code;comment\n"
                       ";2026-01-01T20:00:00+00:00;;coffee;\n",
    "dailycardiovascularage.csv": "id;day;vascular_age\n;2026-01-01;40\n",
    "ringbatterylevel.csv": "timestamp;level;charging;in_charger\n"
                            "2026-01-01T08:00:00+00:00;87;0;1\n",
}


def test_an_export_imports_without_a_series_or_model_object_per_row(tmp_path, monkeypatch):
    for name, text in EXPORT.items():
        write(tmp_path / name, text)
    calls = []
    real = pd.DataFrame.iterrows

    def counted(self):
        calls.append(len(self))
        return real(self)

    monkeypatch.setattr(pd.DataFrame, "iterrows", counted)
    inits: dict = {}

    def count_init(target, args, kwargs):
        name = type(target).__name__
        inits[name] = inits.get(name, 0) + 1

    event.listen(models.Base, "init", count_init, propagate=True)
    try:
        _import(tmp_path)
    finally:
        event.remove(models.Base, "init", count_init)
    assert calls == []
    # rows go to the database as plain dicts; the one model object is the
    # placeholder Activity daytime stress makes for a day with no activity
    assert inits == {"Activity": 1}


def _import(tmp_path):
    engine = create_engine("sqlite://")
    models.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    OuraParser(session).parse_directory(str(tmp_path))
    # every file went in
    for model in (models.Sleep, models.Readiness, models.Activity, models.Resilience,
                  models.SleepSession, models.Workout, models.Meditation,
                  models.HeartRate, models.Temperature, models.RingConfiguration,
                  models.Tag, models.CardiovascularAge, models.RingBattery):
        assert session.query(model).count() > 0, model.__tablename__


@pytest.mark.parametrize("value", [None, float("nan")])
def test_row_id_of_a_blank_id_row_is_unchanged(value):
    """The content ids of blank-id rows are part of every existing database
    (tables that match on id duplicate a row whose id changes)."""
    base = IngestionBase(None)
    df = pd.DataFrame([[value, "2026-01-01", "run"]], columns=["id", "day", "activity"])
    (_, want), = df.iterrows()
    (got,) = base._rows(df)
    assert base._row_id(got) == base._row_id(want)


RECORDS = [
    (models.HeartRate, dict(timestamp=datetime(2026, 1, 1), bpm=55, source="rest")),
    (models.Temperature, dict(timestamp=datetime(2026, 1, 1), skin_temp=33.5)),
    (models.RingBattery, dict(timestamp=datetime(2026, 1, 1), level=87, charging=False)),
    (models.Sleep, dict(id="S", day=date(2026, 1, 1), score=None, contributors={"a": 1})),
    (models.Workout, dict(id="W", day=date(2026, 1, 1), activity=float("nan"))),
    (models.Tag, dict()),
]


@pytest.mark.parametrize("model, kw", RECORDS)
def test_record_is_what_the_model_object_gave(model, kw):
    """_upsert turned each model object into a dict of every column; _record
    makes that dict without the object."""
    obj = model(**kw)
    want = {c.name: getattr(obj, c.name) for c in model.__table__.columns}
    got = IngestionBase(None)._record(model, **kw)
    assert list(got) == list(want)
    assert all(map(same, got.values(), want.values()))


def test_record_refuses_a_name_the_model_has_not():
    with pytest.raises(TypeError):
        models.HeartRate(timestamp=datetime(2026, 1, 1), bmp=55)
    with pytest.raises(TypeError):
        IngestionBase(None)._record(models.HeartRate, timestamp=datetime(2026, 1, 1), bmp=55)
