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
from backend.src.ingestion.base import IngestionBase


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


@pytest.mark.parametrize("value", [None, float("nan")])
def test_row_id_of_a_blank_id_row_is_unchanged(value):
    """The content ids of blank-id rows are part of every existing database
    (tables that match on id duplicate a row whose id changes)."""
    base = IngestionBase(None)
    df = pd.DataFrame([[value, "2026-01-01", "run"]], columns=["id", "day", "activity"])
    (_, want), = df.iterrows()
    (got,) = base._rows(df)
    assert base._row_id(got) == base._row_id(want)
