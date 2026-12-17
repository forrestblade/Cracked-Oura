"""backend/src/ingestion: CSV reading, value parsing and the processors that
write Oura export files into SQLite. Uses an in-memory database."""
from __future__ import annotations

import sqlite3
import zipfile
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy import text as sa_text
from sqlalchemy.orm import sessionmaker

from backend.src import models
from backend.src.ingestion.base import IngestionBase
from backend.src.ingestion.manager import IngestionError, OuraParser


@pytest.fixture
def session():
    engine = create_engine("sqlite://")
    models.Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


@pytest.fixture
def base():
    return IngestionBase(None)


def write(path, text, encoding="utf-8"):
    path.write_text(text, encoding=encoding)
    return path


def rows(session, model):
    return session.execute(select(model)).scalars().all()


# --- _read_csv_robust ----------------------------------------------------------

def test_read_missing_or_empty_file(base, tmp_path):
    assert base._read_csv_robust(str(tmp_path / "nope.csv")) is None
    assert base._read_csv_robust(str(write(tmp_path / "e.csv", ""))) is None


def test_read_semicolon_csv_and_strip_quotes(base, tmp_path):
    p = write(tmp_path / "x.csv",
              'id;day;contributors\n'
              'A;2026-01-01;"{""deep_sleep"": 50}"\n'
              '\n'
              'B;2026-01-02;\n')
    df = base._read_csv_robust(str(p))
    assert df["id"].tolist() == ["A", "B"]
    assert df["contributors"][0] == '{""deep_sleep"": 50}'
    assert base._parse_json_col(df["contributors"][0]) == {"deep_sleep": 50}


def test_read_pads_short_rows_and_truncates_long_ones(base, tmp_path):
    p = write(tmp_path / "x.csv", "a;b;c\n1\n1;2;3;4\n")
    df = base._read_csv_robust(str(p))
    assert df.shape == (2, 3)
    assert df["a"].tolist() == ["1", "1"] and df["b"].isna().tolist() == [True, False]
    assert df.iloc[1].tolist() == ["1", "2", "3"]


def test_read_fills_a_missing_id(base, tmp_path):
    p = write(tmp_path / "x.csv", "id;day;score\n2026-01-01;80\n")
    df = base._read_csv_robust(str(p))
    assert len(df["id"][0]) == 36 and df["day"][0] == "2026-01-01"


def test_read_right_aligns_dailyactivity_rows_missing_leading_columns(base, tmp_path):
    p = write(tmp_path / "dailyactivity.csv", "id;day;score\n2026-01-01;80\n2026-01-02;81\n")
    df = base._read_csv_robust(str(p))
    assert df["id"].tolist() == [None, None]
    assert df["score"].tolist() == ["80", "81"]


def test_read_right_aligned_file_takes_a_full_row_as_it_is(base, tmp_path):
    """A row of the header's length in a right-aligned file is a whole row,
    not one more right-aligned row: it is not shifted (that raised "4
    columns passed, passed data had 5 columns" and failed the file)."""
    p = write(tmp_path / "dailyactivity.csv",
              "id;day;score;steps\n2026-01-01;80;100\na2;2026-01-02;81;200\n")
    df = base._read_csv_robust(str(p))
    assert df["id"].isna().tolist() == [True, False]
    assert df["id"][1] == "a2"
    assert df["day"].tolist() == ["2026-01-01", "2026-01-02"]
    assert df["steps"].tolist() == ["100", "200"]
    assert base.skipped_rows == 0


@pytest.mark.parametrize("name", ["dailyactivity.csv", "sleepmodel.csv"])
def test_read_right_aligned_file_leaves_out_a_row_that_fits_neither_way(
        base, tmp_path, name):
    """Longer than the first row but not the header's length (or longer than
    the header): which columns it lacks is not known, so it is left out and
    counted, and the rows around it keep their places."""
    p = write(tmp_path / name,
              "id;contributors;day;score;steps\n2026-01-01;80;100\n"
              "x;2026-01-02;81;200\n"          # one field more than the first row
              "a3;;2026-01-03;82;300;x\n"      # longer than the header
              "2026-01-04;83;400\n")
    df = base._read_csv_robust(str(p))
    assert df["day"].tolist() == ["2026-01-01", "2026-01-04"]
    assert df["steps"].tolist() == ["100", "400"]
    assert base.skipped_rows == 2


def test_read_right_aligned_rows_shorter_than_the_first_are_read_as_before(base, tmp_path):
    p = write(tmp_path / "dailyactivity.csv",
              "id;day;score;steps\n2026-01-01;80;100\n2026-01-02;81\n")
    df = base._read_csv_robust(str(p))
    assert df["day"].tolist() == ["2026-01-01", "2026-01-02"]
    assert df["score"].tolist() == ["80", "81"]
    assert df["steps"].isna().tolist() == [False, True]


def test_read_hands_pandas_rows_of_the_header_length(base, tmp_path, monkeypatch):
    """A row shorter than the first was left for the DataFrame to pad at the
    end. pandas 3 warns that a ragged list will raise in pandas 4, which
    would fail the whole file; the reader pads it itself."""
    import backend.src.ingestion.base as base_module
    real = base_module.pd.DataFrame
    seen = []

    def frame(data=None, *args, columns=None, **kw):
        if isinstance(data, list) and columns is not None:
            seen.extend(len(r) for r in data)
            assert all(len(r) == len(columns) for r in data), [len(r) for r in data]
        return real(data, *args, columns=columns, **kw)

    monkeypatch.setattr(base_module.pd, "DataFrame", frame)
    for name, text in [
        ("dailyactivity.csv", "id;day;score;steps\n2026-01-01;80;100\n2026-01-02;81\n"),
        ("sleepmodel.csv", "id;day;score;steps\n2026-01-01;80;100\n2026-01-02\n"),
        ("heartrate.csv", "timestamp;bpm;source\n2026-01-01T00:00:00;60\n"),
    ]:
        base._read_csv_robust(str(write(tmp_path / name, text)))
    assert seen == [4, 4, 4, 4, 3]



@pytest.mark.parametrize("name", ["dailyactivity.csv", "sleepmodel.csv"])
def test_read_right_aligned_file_fails_when_most_rows_misfit_a_cut_first_row(
        base, tmp_path, name):
    """The shift comes from the first row. When that row is cut short, every
    normal row is longer than it but shorter than the header and was left
    out, so the import answered success with nothing stored. When the rows
    left out outnumber the rows read the file fails, as it did before
    854a7a9, and the error says why."""
    normal = "".join(f"2026-01-0{d};8{d};{d}00\n" for d in range(2, 10))
    p = write(tmp_path / name, "id;contributors;day;score;steps\n2026-01-01;80\n" + normal)
    with pytest.raises(ValueError, match="8 of 9 rows"):
        base._read_csv_robust(str(p))
    assert base.skipped_rows == 0


def test_read_right_aligned_file_with_as_many_misfits_as_rows_read_goes_in(base, tmp_path):
    p = write(tmp_path / "dailyactivity.csv",
              "id;contributors;day;score;steps\n2026-01-01;80;100\n"
              "x;2026-01-02;81;200\n")
    df = base._read_csv_robust(str(p))
    assert df["day"].tolist() == ["2026-01-01"]
    assert base.skipped_rows == 1

# --- value parsers -------------------------------------------------------------

@pytest.mark.parametrize("val, expected", [
    ("12", 12), ("100.0", 100), ("", None), (None, None), ("abc", None),
    ("nan", None), ("inf", None), ("-1e400", None), ([1], None),
    # SQLite's INTEGER is 64-bit signed: a bigger number failed the file
    # ("Python int too large to convert to SQLite INTEGER").
    (str(2**63 - 1), 2**63 - 1), (str(-2**63), -2**63),
    (str(2**63), None), (str(-2**63 - 1), None), ("1e19", None),
    ("4411443434411312211424122411342233243233", None),
    (float("inf"), None), (float("nan"), None), (7.9, 7),
])
def test_parse_int(base, val, expected):
    assert base._parse_int(val) == expected


@pytest.mark.parametrize("val, expected", [
    ("36.6", 36.6), ("", None), (None, None), ("abc", None), ("7", 7.0),
    ([1], None), (float("nan"), None), ("nan", None),
])
def test_parse_float(base, val, expected):
    assert base._parse_float(val) == expected


def test_parse_dates(base):
    assert base._parse_date("2026-01-02") == date(2026, 1, 2)
    assert base._parse_date('"2026-01-02"') == date(2026, 1, 2)
    assert base._parse_date(date(2026, 1, 3)) == date(2026, 1, 3)
    assert base._parse_date("") is None and base._parse_date(float("nan")) is None
    assert base._parse_datetime("2026-01-02T03:04:05") == datetime(2026, 1, 2, 3, 4, 5)
    assert base._parse_datetime("2026-01-02T03:04:05.123+02:00").utcoffset().seconds == 7200
    assert base._parse_datetime("nonsense") is None
    assert base._parse_datetime("") is None


@pytest.mark.parametrize("val, expected", [
    ('{"a": 1}', {"a": 1}), ('"{""a"": 1}"', {"a": 1}), ("[1, 2]", [1, 2]),
    ("", None), ("null", None), ("{oops", None), (float("nan"), None),
    ({"a": 1}, {"a": 1}),
])
def test_parse_json_col(base, val, expected):
    assert base._parse_json_col(val) == expected


T = datetime(2026, 1, 1, 22, 0)


@pytest.mark.parametrize("val, values", [
    ("4422", [4, 4, 2, 2]),
    ('{"interval": 300, "items": [50, null, 52]}', [50, None, 52]),
    ("[1.5, 2.5]", [1.5, 2.5]),
    ("['a', 'b']", ["a", "b"]),
    ("1.0, 2.0", [1.0, 2.0]),
    ({"items": [9]}, [9]),
    ([7, 8], [7, 8]),
    (3, [3]),
])
def test_sequence_formats(base, val, values):
    out = base._parse_sequence_to_timestamped_list(val, T, 30)
    assert [o["value"] for o in out] == values
    assert out[0]["timestamp"] == "2026-01-01T22:00:00"
    if len(out) > 1:
        assert out[1]["timestamp"] == "2026-01-01T22:00:30"


def test_sequence_of_dicts_keeps_fields(base):
    out = base._parse_sequence_to_timestamped_list('[{"bpm": 50}, {"bpm": 51}]', T, 300)
    assert out == [{"bpm": 50, "timestamp": "2026-01-01T22:00:00"},
                   {"bpm": 51, "timestamp": "2026-01-01T22:05:00"}]


@pytest.mark.parametrize("val", ["", None, float("nan"), "[]", '{"items": []}', "   "])
def test_empty_sequences_are_none(base, val):
    assert base._parse_sequence_to_timestamped_list(val, T, 30) is None


# --- processors via parse_directory ----------------------------------------------

def test_heart_rate_and_temperature(session, tmp_path):
    write(tmp_path / "heartrate.csv",
          "timestamp;bpm;source\n"
          "2026-01-01T01:00:00;60;rest\n"
          "2026-01-01T01:05:00;;rest\n"
          "2026-01-01T01:10:00;62;awake\n")
    write(tmp_path / "temperature.csv",
          "timestamp;skin_temp\n2026-01-01T01:00:00;93.2\n2026-01-01T01:10:00;x\n")
    OuraParser(session).parse_directory(str(tmp_path))
    hr = rows(session, models.HeartRate)
    assert [(r.bpm, r.source) for r in hr] == [(60, "rest"), (62, "awake")]
    assert [r.skin_temp for r in rows(session, models.Temperature)] == [93.2]


def test_reingest_updates_instead_of_duplicating(session, tmp_path):
    p = write(tmp_path / "heartrate.csv", "timestamp;bpm;source\n2026-01-01T01:00:00;60;rest\n")
    OuraParser(session).parse_directory(str(tmp_path))
    write(p, "timestamp;bpm;source\n2026-01-01T01:00:00;65;rest\n")
    OuraParser(session).parse_directory(str(tmp_path))
    assert [r.bpm for r in rows(session, models.HeartRate)] == [65]


def test_sleep_merges_sleeptime_and_spo2(session, tmp_path):
    write(tmp_path / "dailysleep.csv",
          'id;day;score;contributors\nA;2026-01-01;80;"{""deep_sleep"": 50}"\n')
    write(tmp_path / "sleeptime.csv",
          "id;day;recommendation;status\nT;2026-01-01;earlier;ok\n")
    write(tmp_path / "dailyspo2.csv",
          'id;day;spo2_percentage;breathing_disturbance_index\n'
          'S;2026-01-01;"{""average"": 96.5}";3\n')
    OuraParser(session).parse_directory(str(tmp_path))
    (s,) = rows(session, models.Sleep)
    assert (s.id, s.day, s.score) == ("A", date(2026, 1, 1), 80)
    assert s.contributors == {"deep_sleep": 50}
    assert (s.recommendation, s.status) == ("earlier", "ok")
    assert (s.average_spo2, s.breathing_disturbance_index) == (96.5, 3)


def test_readiness_merges_stress_and_dedupes_days(session, tmp_path):
    write(tmp_path / "dailyreadiness.csv",
          "id;day;score;temperature_deviation;contributors\n"
          "R1;2026-01-01;70;0.1;\nR2;2026-01-01;75;-0.2;\n")
    write(tmp_path / "dailystress.csv",
          "id;day;stress_high;recovery_high;day_summary\nX;2026-01-01;3600;1800;normal\n")
    OuraParser(session).parse_directory(str(tmp_path))
    (r,) = rows(session, models.Readiness)
    assert (r.score, r.temperature_deviation) == (75, -0.2)
    assert (r.stress_high, r.recovery_high, r.day_summary) == (3600, 1800, "normal")


def test_resilience_flattens_contributors(session, tmp_path):
    write(tmp_path / "dailyresilience.csv",
          'id;day;level;contributors\n'
          'Z;2026-01-01;solid;"{""sleep_recovery"": 60, ""stress"": 40}"\n')
    OuraParser(session).parse_directory(str(tmp_path))
    (r,) = rows(session, models.Resilience)
    assert (r.level, r.sleep_recovery, r.daytime_recovery, r.stress) == (
        "solid", 60.0, None, 40.0)


def test_activity_then_daytime_stress(session, tmp_path):
    write(tmp_path / "dailyactivity.csv",
          "id;day;score;steps;class_5_min\nA;2026-01-01;88;9000;0012\n")
    write(tmp_path / "daytimestress.csv",
          "timestamp;stress_value;recovery_value\n"
          "2026-01-01T10:00:00;20;\n2026-01-01T10:15:00;30;5\n"
          "2026-01-02T09:00:00;10;0\n")
    OuraParser(session).parse_directory(str(tmp_path))
    acts = {a.day: a for a in rows(session, models.Activity)}
    a = acts[date(2026, 1, 1)]
    assert (a.score, a.steps) == (88, 9000)
    assert [c["value"] for c in a.class_5_min] == [0, 0, 1, 2]
    assert a.stress == [
        {"timestamp": "2026-01-01T10:00:00", "stress": 20, "recovery": None},
        {"timestamp": "2026-01-01T10:15:00", "stress": 30, "recovery": 5}]
    assert acts[date(2026, 1, 2)].score is None  # placeholder day for stress


def test_sleep_session_sequences_start_at_bedtime(session, tmp_path):
    write(tmp_path / "sleepmodel.csv",
          "id;day;bedtime_start;bedtime_end;type;sleep_phase_5_min;heart_rate\n"
          'S1;2026-01-02;2026-01-01T23:00:00;2026-01-02T07:00:00;long_sleep;4412;'
          '"{""interval"": 300, ""items"": [55, 54]}"\n')
    OuraParser(session).parse_directory(str(tmp_path))
    (s,) = rows(session, models.SleepSession)
    assert s.type == "long_sleep" and s.start_time == datetime(2026, 1, 1, 23, 0)
    assert [p["value"] for p in s.sleep_phase_5_min] == [4, 4, 1, 2]
    assert s.hr_data[1] == {"timestamp": "2026-01-01T23:05:00", "value": 54}


def test_workouts_tags_battery_and_config(session, tmp_path):
    write(tmp_path / "workout.csv",
          "id;day;start_datetime;end_datetime;activity;calories;distance;intensity\n"
          "W;2026-01-01;2026-01-01T07:00:00;2026-01-01T07:30:00;running;300.5;5000;hard\n")
    write(tmp_path / "enhancedtag.csv",
          "id;start_time;end_time;tag_type_code;comment\nG;2026-01-01T20:00:00;;coffee;late\n")
    write(tmp_path / "ringbatterylevel.csv",
          "timestamp;level;charging;in_charger\n2026-01-01T08:00:00;87;0;0\n"
          "2026-01-01T09:00:00;88;1;1\n")
    write(tmp_path / "ringconfiguration.csv",
          "id;firmware_version;size;color;hardware_type\nC;2.9.1;9;black;gen4\n")
    OuraParser(session).parse_directory(str(tmp_path))
    (w,) = rows(session, models.Workout)
    assert (w.activity, w.calories, w.distance) == ("running", 300.5, 5000.0)
    assert [t.tag_type_code for t in rows(session, models.Tag)] == ["coffee"]
    assert [(b.level, b.charging) for b in rows(session, models.RingBattery)] == [
        (87, False), (88, True)]
    (c,) = rows(session, models.RingConfiguration)
    assert (c.firmware_version, c.size) == ("2.9.1", 9)


def test_parse_zip_finds_nested_folder(session, tmp_path):
    z = tmp_path / "export.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("Oura/data/dailyactivity.csv", "id;day;score\nA;2026-01-01;77\n")
        zf.writestr("Oura/data/heartrate.csv", "timestamp;bpm;source\n2026-01-01T01:00:00;60;rest\n")
    OuraParser(session).parse_zip(str(z))
    assert [a.score for a in rows(session, models.Activity)] == [77]
    assert len(rows(session, models.HeartRate)) == 1


def test_parse_zip_rejects_a_non_zip(session, tmp_path, caplog):
    p = write(tmp_path / "x.zip", "not a zip")
    OuraParser(session).parse_zip(str(p))
    assert "Invalid ZIP" in caplog.text


def test_batch_upsert_splits_large_inputs(session, monkeypatch):
    # Small batches show the split (2,500 real rows took over a second and
    # passed just the same without any split).
    b = IngestionBase(session)
    sizes = []
    upsert = b._execute_upsert
    monkeypatch.setattr(b, "_execute_upsert",
                        lambda m, d, i, k: (sizes.append(len(d)), upsert(m, d, i, k)))
    data = [models.HeartRate(timestamp=datetime(2026, 1, 1, 0, 0, i),
                             bpm=60, source="") for i in range(25)]
    b._batch_upsert(models.HeartRate, data, ["timestamp"], batch_size=10)
    assert sizes == [10, 10, 5]
    assert len(rows(session, models.HeartRate)) == 25


# SQLite's default cap on variables in one statement since 3.32. Some
# builds raise it (Ubuntu's allows 250,000), so these tests set the cap on
# their own connections and fail the same way on every machine.
SQLITE_DEFAULT_VARIABLE_LIMIT = 32766


def capped_session(limit):
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def cap(dbapi_conn, _):
        dbapi_conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, limit)

    models.Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def import_history(tmp_path, limit, filename, n, prefix):
    """Imports n days of one daily file, then one heart-rate row after it;
    returns the session."""
    start = date(2015, 1, 1)
    lines = ["id;day;score"] + [
        f"{prefix}-{i};{(start + timedelta(days=i)).isoformat()};70" for i in range(n)]
    write(tmp_path / filename, "\n".join(lines) + "\n")
    write(tmp_path / "heartrate.csv",
          "timestamp;bpm;source\n2026-01-01T01:00:00;60;rest\n")
    session = capped_session(limit)
    OuraParser(session).parse_directory(str(tmp_path))
    return session


def test_years_of_activity_go_in(tmp_path):
    """Activity has 26 columns, so one multi-row INSERT of more than 1,260
    days passes SQLite's default cap and fails with "too many SQL variables".
    (Built here as rows, not a CSV: when dates were parsed per row, the
    processor made this test take several seconds.)"""
    n = 1300
    assert n * len(models.Activity.__table__.columns) > SQLITE_DEFAULT_VARIABLE_LIMIT
    start = date(2015, 1, 1)
    data = [models.Activity(id=f"A-{i}", day=start + timedelta(days=i), score=70)
            for i in range(n)]
    session = capped_session(SQLITE_DEFAULT_VARIABLE_LIMIT)
    try:
        IngestionBase(session)._upsert(models.Activity, data, ["day"])
        assert session.scalar(select(func.count()).select_from(models.Activity)) == n
    finally:
        session.close()


# The other models that went in as one INSERT. A real history past the
# 32,766 cap (1,057 sleep sessions; 3,641 days of Sleep or Readiness) took
# 5 to 15 s through the processors with per-row date parsing (3,700 days
# of Sleep: 1.2 s since), so these lower the cap to the old
# default of 999 and import just past it.
@pytest.mark.parametrize("name, filename", [
    ("SleepSession", "sleepmodel.csv"),
    ("Sleep", "dailysleep.csv"),
    ("Readiness", "dailyreadiness.csv"),
    ("Activity", "dailyactivity.csv"),
])
def test_a_history_past_the_variable_cap_imports_whole(tmp_path, name, filename):
    model = getattr(models, name)
    n = 999 // len(model.__table__.columns) + 5
    session = import_history(tmp_path, 999, filename, n, name)
    try:
        assert session.scalar(select(func.count()).select_from(model)) == n
        assert len(rows(session, models.HeartRate)) == 1
    finally:
        session.close()


def test_rows_without_a_timestamp_are_skipped_not_fatal(session, tmp_path):
    """One bad timestamp used to fail the whole batch with a NOT NULL error
    and abort the files after it."""
    write(tmp_path / "heartrate.csv",
          "timestamp;bpm;source\n2026-01-01T01:00:00;60;rest\n;61;rest\nbad;62;rest\n")
    write(tmp_path / "temperature.csv", "timestamp;skin_temp\n;93.0\n2026-01-01T01:00:00;93.2\n")
    write(tmp_path / "ringbatterylevel.csv",
          "timestamp;level;charging;in_charger\nnope;50;0;0\n2026-01-01T08:00:00;87;0;0\n")
    write(tmp_path / "ringconfiguration.csv", "id;firmware_version\nC;2.9.1\n")
    OuraParser(session).parse_directory(str(tmp_path))
    assert [r.bpm for r in rows(session, models.HeartRate)] == [60]
    assert [r.skin_temp for r in rows(session, models.Temperature)] == [93.2]
    assert [r.level for r in rows(session, models.RingBattery)] == [87]
    assert len(rows(session, models.RingConfiguration)) == 1


def test_daytime_stress_across_a_dst_change_and_bad_rows(session, tmp_path):
    """pd.to_datetime on the whole column raised on mixed UTC offsets (any
    file spanning a DST change) and on one bad value, aborting the import."""
    write(tmp_path / "daytimestress.csv",
          "timestamp;stress_value;recovery_value\n"
          "2026-03-07T10:00:00.000-06:00;20;1\n"
          "not a time;5;5\n"
          "2026-03-08T10:00:00.000-05:00;30;2\n")
    write(tmp_path / "heartrate.csv", "timestamp;bpm;source\n2026-03-08T01:00:00;60;rest\n")
    OuraParser(session).parse_directory(str(tmp_path))
    acts = {a.day: a.stress for a in rows(session, models.Activity)}
    assert acts == {
        date(2026, 3, 7): [{"timestamp": "2026-03-07T10:00:00-06:00", "stress": 20, "recovery": 1}],
        date(2026, 3, 8): [{"timestamp": "2026-03-08T10:00:00-05:00", "stress": 30, "recovery": 2}],
    }
    assert len(rows(session, models.HeartRate)) == 1


def test_blank_ids_get_their_own_id(session, tmp_path):
    """str(row.get("id", uuid4())) turned a blank id into "" (or "nan"), so
    every id-less row upserted onto the same key and only the last survived.
    The id made for such a row must also be stable, or re-imports duplicate."""
    write(tmp_path / "enhancedtag.csv",
          "id;start_time;end_time;tag_type_code;comment\n"
          ";2026-01-01T20:00:00;;coffee;\n;2026-01-02T20:00:00;;alcohol;\n")
    write(tmp_path / "workout.csv",
          "id;day;start_datetime;activity\n"
          ";2026-01-01;2026-01-01T07:00:00;running\n;2026-01-02;2026-01-02T07:00:00;cycling\n")
    write(tmp_path / "session.csv",
          "id;day;start_datetime;type\n;2026-01-01;2026-01-01T07:00:00;breathing\n"
          ";2026-01-02;2026-01-02T07:00:00;meditation\n")
    write(tmp_path / "ringconfiguration.csv", "id;firmware_version\n;1.0\n;1.1\n")
    OuraParser(session).parse_directory(str(tmp_path))
    OuraParser(session).parse_directory(str(tmp_path))  # re-import: no duplicates
    for model in (models.Tag, models.Workout, models.Meditation, models.RingConfiguration):
        ids = [r.id for r in rows(session, model)]
        assert len(ids) == 2, model.__tablename__
        assert all(len(i) == 36 for i in ids), model.__tablename__


def test_rows_without_an_id_field_survive_a_reimport(session, tmp_path):
    """A row one field short of an id-first header got a random uuid4 id
    from the reader, so each re-import added the workout, session or tag
    again under a new id."""
    write(tmp_path / "enhancedtag.csv",
          "id;start_time;end_time;tag_type_code;comment\n"
          "2026-01-01T20:00:00;;coffee;\n2026-01-02T20:00:00;;alcohol;\n")
    write(tmp_path / "workout.csv",
          "id;day;start_datetime;activity\n"
          "2026-01-01;2026-01-01T07:00:00;running\n2026-01-02;2026-01-02T07:00:00;cycling\n")
    write(tmp_path / "session.csv",
          "id;day;start_datetime;type\n2026-01-01;2026-01-01T07:00:00;breathing\n"
          "2026-01-02;2026-01-02T07:00:00;meditation\n")
    models_ = (models.Tag, models.Workout, models.Meditation)
    OuraParser(session).parse_directory(str(tmp_path))
    first = {m: sorted(r.id for r in rows(session, m)) for m in models_}
    OuraParser(session).parse_directory(str(tmp_path))
    for model, ids in first.items():
        assert len(set(ids)) == 2, model.__tablename__
        assert sorted(r.id for r in rows(session, model)) == ids, model.__tablename__
    assert sorted(w.activity for w in rows(session, models.Workout)) == ["cycling", "running"]


def test_identical_lines_without_an_id_are_one_row(session, tmp_path):
    """A missing id is made from the line itself (44aecb8), so two identical
    lines get one id and the upsert keeps one row; before, each got a
    random id and both were stored. One row is right: the lines say
    nothing that tells them apart, a line repeated with its id already
    collapses the same way, and an id that also counted the line's place
    would change, and duplicate the row, when the export gains a line
    above it. Blank ids (the field there but empty) behave the same."""
    write(tmp_path / "enhancedtag.csv",
          "id;start_time;end_time;tag_type_code;comment\n"
          "2026-01-01T20:00:00;;coffee;\n2026-01-01T20:00:00;;coffee;\n"
          ";2026-01-02T20:00:00;;alcohol;\n;2026-01-02T20:00:00;;alcohol;\n"
          "2026-01-03T20:00:00;;coffee;\n")
    OuraParser(session).parse_directory(str(tmp_path))
    OuraParser(session).parse_directory(str(tmp_path))
    tags = rows(session, models.Tag)
    assert sorted((t.start_time.day, t.tag_type_code) for t in tags) == [
        (1, "coffee"), (2, "alcohol"), (3, "coffee")]


def test_blank_readiness_ids_do_not_abort_the_import(session, tmp_path):
    """A blank id went in as "" for every row, the second row hit the
    UNIQUE id constraint and the import stopped before activity and the
    files after it."""
    write(tmp_path / "dailyreadiness.csv", "id;day;score\n;2026-01-01;70\n;2026-01-02;71\n")
    write(tmp_path / "dailyactivity.csv", "id;day;score\nA;2026-01-01;80\n")
    OuraParser(session).parse_directory(str(tmp_path))
    ready = rows(session, models.Readiness)
    assert sorted(r.score for r in ready) == [70, 71]
    assert all(r.id for r in ready)
    assert [a.score for a in rows(session, models.Activity)] == [80]


def test_blank_daily_ids_survive_a_reimport(session, tmp_path):
    """These four made a random uuid4 for a blank id, so every re-import
    gave the same day a new id; _row_id gives the same one each time."""
    files = {models.Readiness: "dailyreadiness.csv", models.Resilience: "dailyresilience.csv",
             models.Activity: "dailyactivity.csv", models.Sleep: "dailysleep.csv"}
    for name in files.values():
        write(tmp_path / name, "id;day;score\n;2026-01-01;70\n;2026-01-02;71\n")
    OuraParser(session).parse_directory(str(tmp_path))
    first = {m: sorted(r.id for r in rows(session, m)) for m in files}
    OuraParser(session).parse_directory(str(tmp_path))
    for model, ids in first.items():
        assert len(set(ids)) == 2, model.__tablename__
        assert sorted(r.id for r in rows(session, model)) == ids, model.__tablename__


def test_utf8_bom_does_not_hide_the_first_column(base, tmp_path):
    """Excel and other Windows tools save CSVs with a BOM; the first header
    then read as '\\ufeffid' and the id column was lost."""
    p = write(tmp_path / "workout.csv", "id;day\nW1;2026-01-01\n", encoding="utf-8-sig")
    df = base._read_csv_robust(str(p))
    assert df.columns.tolist() == ["id", "day"] and df["id"][0] == "W1"


def test_readiness_without_dailystress(session, tmp_path):
    write(tmp_path / "dailyreadiness.csv", "id;day;score\nR;2026-01-01;70\n")
    OuraParser(session).parse_directory(str(tmp_path))
    assert [(r.id, r.score) for r in rows(session, models.Readiness)] == [("R", 70)]


def test_dailystress_alone_still_gives_readiness_rows(session, tmp_path):
    write(tmp_path / "dailystress.csv",
          "id;day;stress_high;recovery_high;day_summary\nX;2026-01-01;3600;1800;normal\n")
    OuraParser(session).parse_directory(str(tmp_path))
    (r,) = rows(session, models.Readiness)
    assert (r.day, r.stress_high, r.day_summary) == (date(2026, 1, 1), 3600, "normal")


def test_days_only_in_the_merged_file_keep_their_rows(session, tmp_path):
    """The outer merges keep days that only dailystress, sleeptime or
    dailyspo2 has; those rows have no id (NaN) and each needs its own."""
    write(tmp_path / "dailyreadiness.csv", "id;day;score\nR;2026-01-01;70\n")
    write(tmp_path / "dailystress.csv",
          "id;day;stress_high\nX2;2026-01-02;10\nX3;2026-01-03;20\n")
    write(tmp_path / "dailysleep.csv", "id;day;score\nS;2026-01-01;80\n")
    write(tmp_path / "sleeptime.csv", "id;day;status\nT2;2026-01-02;ok\n")
    write(tmp_path / "dailyspo2.csv",
          "id;day;breathing_disturbance_index\nO3;2026-01-03;3\n")
    OuraParser(session).parse_directory(str(tmp_path))
    ready = {r.day.day: r for r in rows(session, models.Readiness)}
    assert sorted(ready) == [1, 2, 3]
    assert ready[1].id == "R" and (ready[2].stress_high, ready[3].stress_high) == (10, 20)
    assert len({r.id for r in ready.values()}) == 3 and "nan" not in {r.id for r in ready.values()}
    sleep = {s.day.day: s for s in rows(session, models.Sleep)}
    assert sorted(sleep) == [1, 2, 3]
    assert (sleep[2].status, sleep[3].breathing_disturbance_index) == ("ok", 3)
    assert len({s.id for s in sleep.values()}) == 3 and "nan" not in {s.id for s in sleep.values()}


@pytest.mark.parametrize("name, cells", [
    ("sleeptime.csv", "id;day;recommendation;status\nT;2026-01-01;earlier;ok\n"),
    ("dailyspo2.csv", "id;day;breathing_disturbance_index\nO;2026-01-01;3\n"),
])
def test_sleeptime_or_spo2_without_dailysleep(session, tmp_path, name, cells):
    write(tmp_path / name, cells)
    OuraParser(session).parse_directory(str(tmp_path))
    (s,) = rows(session, models.Sleep)
    assert s.day == date(2026, 1, 1)
    assert (s.status, s.breathing_disturbance_index) in {("ok", None), (None, 3)}


def test_activity_day_from_timestamp_when_day_is_blank(session, tmp_path):
    write(tmp_path / "dailyactivity.csv",
          "id;day;timestamp;score\nA;;2026-01-05T04:00:00;70\n")
    OuraParser(session).parse_directory(str(tmp_path))
    assert [(a.day, a.score) for a in rows(session, models.Activity)] == [(date(2026, 1, 5), 70)]


def test_sleep_session_without_bedtime_starts_at_midnight(session, tmp_path):
    write(tmp_path / "sleepmodel.csv",
          "id;day;bedtime_start;type;sleep_phase_5_min\nS;2026-01-02;;rest;41\n")
    OuraParser(session).parse_directory(str(tmp_path))
    (s,) = rows(session, models.SleepSession)
    assert s.start_time == datetime(2026, 1, 2)
    assert s.sleep_phase_5_min[0]["timestamp"] == "2026-01-02T00:00:00"


def test_heart_rate_without_a_source_column_stores_blank(session, tmp_path):
    write(tmp_path / "heartrate.csv", "timestamp;bpm\n2026-01-01T01:00:00;60\n")
    OuraParser(session).parse_directory(str(tmp_path))
    assert [(r.bpm, r.source) for r in rows(session, models.HeartRate)] == [(60, "")]


def test_failed_upsert_rolls_back_and_raises(session):
    """A failed batch must be rolled back, not left as an open transaction
    holding the database, and must not pass silently."""
    b = IngestionBase(session)
    with pytest.raises(Exception, match="NOT NULL"):
        b._upsert(models.RingBattery, [{"timestamp": datetime(2026, 1, 1), "level": None,
                                        "charging": False, "in_charger": False}],
                  ["timestamp"])
    assert not session.in_transaction()  # no write lock left on the file
    b._upsert(models.HeartRate, [models.HeartRate(timestamp=datetime(2026, 1, 1),
                                                  bpm=60, source="")], ["timestamp"])
    assert len(rows(session, models.HeartRate)) == 1


@pytest.mark.parametrize("filename, table, line", [
    ("heartrate.csv", "heart_rate", "{ts};{v};rest"),
    ("temperature.csv", "temperature", "{ts};{v}"),
])
def test_a_file_that_fails_part_way_changes_nothing(session, tmp_path, filename, table, line):
    """These files go in 1,000 rows a batch. Each batch was committed on
    its own, so a batch that failed left the ones before it in while the
    error said the file could not be imported. Now the file goes in whole
    or not at all, and rows from an earlier import keep their values."""
    header = {"heartrate.csv": "timestamp;bpm;source",
              "temperature.csv": "timestamp;skin_temp"}[filename]
    model = {"heartrate.csv": models.HeartRate, "temperature.csv": models.Temperature}[filename]
    value = {"heartrate.csv": "bpm", "temperature.csv": "skin_temp"}[filename]
    start = datetime(2026, 1, 1)

    def text(values):
        return "\n".join([header] + [
            line.format(ts=(start + timedelta(minutes=i)).isoformat(), v=v)
            for i, v in enumerate(values)]) + "\n"

    write(tmp_path / filename, text([50]))
    OuraParser(session).parse_directory(str(tmp_path))
    # The database turns down one row in the second batch.
    session.execute(sa_text(
        f"CREATE TRIGGER no99 BEFORE INSERT ON {table} WHEN NEW.{value} = 99 "
        "BEGIN SELECT RAISE(ABORT, 'turned down'); END"))
    session.commit()
    write(tmp_path / filename, text([60] * 1200 + [99] + [60] * 10))
    with pytest.raises(IngestionError, match=filename):
        OuraParser(session).parse_directory(str(tmp_path))
    assert [getattr(r, value) for r in rows(session, model)] == [50]


def test_a_literal_nan_id_is_treated_as_blank(session, tmp_path):
    write(tmp_path / "enhancedtag.csv",
          "id;start_time;tag_type_code\nnan;2026-01-01T20:00:00;coffee\n"
          "NaN;2026-01-02T20:00:00;alcohol\n")
    OuraParser(session).parse_directory(str(tmp_path))
    ids = [t.id for t in rows(session, models.Tag)]
    assert len(ids) == 2 and all(len(i) == 36 for i in ids)


def test_one_unreadable_file_does_not_drop_the_files_after_it(session, tmp_path):
    """parse_directory had no catch per file: the first file that raised
    ended the import, and every file after it was skipped. Now the others
    go in and the error, raised at the end, names the files that failed."""
    bad = b"id;day;score\nS;2026-01-01;\xff\xfe80\n"  # not UTF-8
    (tmp_path / "sleeptime.csv").write_bytes(bad)
    (tmp_path / "workout.csv").write_bytes(bad)
    write(tmp_path / "dailysleep.csv", "id;day;score\nS;2026-01-01;80\n")
    write(tmp_path / "dailyreadiness.csv", "id;day;score\nR;2026-01-01;70\n")
    write(tmp_path / "dailyactivity.csv", "id;day;score\nA;2026-01-01;60\n")
    write(tmp_path / "session.csv",
          "id;day;start_datetime;end_datetime;type\nE;2026-01-01;2026-01-01T07:00:00;;breath\n")
    write(tmp_path / "heartrate.csv", "timestamp;bpm;source\n2026-01-01T01:00:00;60;rest\n")
    write(tmp_path / "ringbatterylevel.csv",
          "timestamp;level;charging;in_charger\n2026-01-01T08:00:00;87;0;0\n")
    with pytest.raises(Exception) as err:
        OuraParser(session).parse_directory(str(tmp_path))
    assert "sleeptime.csv" in str(err.value) and "workout.csv" in str(err.value)
    # dailysleep.csv merges with sleeptime.csv, so it waits for it.
    assert "dailysleep.csv" in str(err.value)
    assert rows(session, models.Sleep) == []
    assert [r.score for r in rows(session, models.Readiness)] == [70]
    assert [a.score for a in rows(session, models.Activity)] == [60]
    assert [m.type for m in rows(session, models.Meditation)] == ["breath"]
    assert [h.bpm for h in rows(session, models.HeartRate)] == [60]
    assert [b.level for b in rows(session, models.RingBattery)] == [87]
    assert rows(session, models.Workout) == []


GOOD_GROUPS = {
    "dailysleep.csv": "id;day;score\nS;2026-01-01;80\n",
    "sleeptime.csv": "id;day;recommendation;status\nT;2026-01-01;earlier;ok\n",
    "dailyspo2.csv": 'id;day;spo2_percentage;breathing_disturbance_index\n'
                     'P;2026-01-01;{""average"": 97.5};3\n',
    "dailyreadiness.csv": "id;day;score\nR;2026-01-01;70\n",
    "dailystress.csv": "id;day;stress_high;recovery_high;day_summary\n"
                       "X;2026-01-01;3600;1800;normal\n",
    "dailyactivity.csv": "id;day;score;steps\nA;2026-01-01;77;5000\n",
    "daytimestress.csv": "timestamp;stress_value;recovery_value\n"
                         "2026-01-01T12:00:00;40;10\n",
}
STRESS = [{"timestamp": "2026-01-01T12:00:00", "stress": 40, "recovery": 10}]


def sleep_and_readiness(session):
    session.expire_all()
    return ([(s.score, s.recommendation, s.status, s.average_spo2,
              s.breathing_disturbance_index) for s in rows(session, models.Sleep)],
            [(r.score, r.stress_high, r.day_summary) for r in rows(session, models.Readiness)],
            [(a.score, a.steps, a.stress) for a in rows(session, models.Activity)])


@pytest.mark.parametrize("bad, waits", [
    ("sleeptime.csv", "dailysleep.csv"),
    ("dailyspo2.csv", "dailysleep.csv"),
    ("dailysleep.csv", None),
    ("dailystress.csv", "dailyreadiness.csv"),
    ("dailyreadiness.csv", None),
    ("daytimestress.csv", None),
    ("dailyactivity.csv", None),
])
def test_an_unreadable_file_of_a_merge_keeps_what_its_partners_stored(
        session, tmp_path, bad, waits):
    """dailysleep.csv is stored merged with sleeptime.csv and dailyspo2.csv,
    dailyreadiness.csv with dailystress.csv, one row per day. When one of
    them could not be read the rest went in alone, and the upsert set the
    missing file's columns to NULL on every day stored before. Now the
    whole group waits; the error names every file of it that was held.
    daytimestress.csv fills the stress column of dailyactivity.csv's rows;
    the activity upsert set it to NULL first, so an unreadable
    daytimestress.csv blanked every stored day's readings. Now the upsert
    leaves stress alone and dailyactivity.csv need not wait."""
    for name, text in GOOD_GROUPS.items():
        write(tmp_path / name, text)
    OuraParser(session).parse_directory(str(tmp_path))
    before = sleep_and_readiness(session)
    assert before == ([(80, "earlier", "ok", 97.5, 3)], [(70, 3600, "normal")],
                      [(77, 5000, STRESS)])

    (tmp_path / bad).write_bytes(b"id;day;score\nB;2026-01-01;\xff\xfe\n")
    with pytest.raises(IngestionError) as err:
        OuraParser(session).parse_directory(str(tmp_path))
    assert bad in err.value.failures
    if waits:
        assert waits in err.value.failures and bad in str(err.value.failures[waits])
    assert sleep_and_readiness(session) == before


@pytest.mark.parametrize("gone", [
    "sleeptime.csv", "dailyspo2.csv", "dailysleep.csv",
    "dailystress.csv", "dailyreadiness.csv", "daytimestress.csv",
])
@pytest.mark.parametrize("how", ["missing", "header only"])
def test_a_partner_file_left_out_of_an_export_blanks_nothing(session, tmp_path, gone, how):
    """Re-importing an export without one file of a merged group went in
    without error and set that file's columns to NULL on every stored
    day. Now a file that is missing or has no rows leaves its columns as
    they are."""
    for name, text in GOOD_GROUPS.items():
        write(tmp_path / name, text)
    OuraParser(session).parse_directory(str(tmp_path))
    before = sleep_and_readiness(session)
    if how == "missing":
        (tmp_path / gone).unlink()
    else:
        write(tmp_path / gone, GOOD_GROUPS[gone].split("\n")[0] + "\n")
    OuraParser(session).parse_directory(str(tmp_path))
    assert sleep_and_readiness(session) == before


@pytest.mark.parametrize("name, text", [
    ("sleeptime.csv", "id;recommendation;status\nT;later;bad\n"),
    ("dailyspo2.csv", "id;breathing_disturbance_index\nP;9\n"),
    ("dailystress.csv", "id;stress_high;day_summary\nX;1;stressful\n"),
])
def test_a_partner_file_without_a_day_column_blanks_nothing(session, tmp_path, name, text):
    """Such a file cannot be merged by day and is left out of the merge;
    its columns stay as stored."""
    for n, t in GOOD_GROUPS.items():
        write(tmp_path / n, t)
    OuraParser(session).parse_directory(str(tmp_path))
    before = sleep_and_readiness(session)
    write(tmp_path / name, text)
    OuraParser(session).parse_directory(str(tmp_path))
    assert sleep_and_readiness(session) == before


def test_the_files_that_are_there_still_update_their_columns(session, tmp_path):
    for name, text in GOOD_GROUPS.items():
        write(tmp_path / name, text)
    OuraParser(session).parse_directory(str(tmp_path))
    for name in ("sleeptime.csv", "dailyreadiness.csv", "daytimestress.csv"):
        (tmp_path / name).unlink()
    write(tmp_path / "dailysleep.csv", "id;day;score\nS;2026-01-01;81\n")
    write(tmp_path / "dailyspo2.csv", "id;day;breathing_disturbance_index\nP;2026-01-01;4\n")
    write(tmp_path / "dailystress.csv", "id;day;stress_high\nX;2026-01-01;60\n")
    write(tmp_path / "dailyactivity.csv", "id;day;score;steps\nA;2026-01-01;78;6000\n")
    OuraParser(session).parse_directory(str(tmp_path))
    # dailyspo2.csv's file has no spo2_percentage column now: its average is blank.
    assert sleep_and_readiness(session) == (
        [(81, "earlier", "ok", None, 4)], [(70, 60, None)], [(78, 6000, STRESS)])



@pytest.mark.parametrize("with_dailysleep", [True, False])
def test_a_changed_sleeptime_file_updates_the_stored_days(session, tmp_path, with_dailysleep):
    """A re-import with a changed sleeptime.csv sets its columns on the days
    already stored, merged with dailysleep.csv or alone. Marking it as not
    given would keep the old values (Quinn's surviving mutant, S6)."""
    for name, text in GOOD_GROUPS.items():
        write(tmp_path / name, text)
    OuraParser(session).parse_directory(str(tmp_path))
    if not with_dailysleep:
        (tmp_path / "dailysleep.csv").unlink()
    write(tmp_path / "sleeptime.csv",
          "id;day;optimal_bedtime;recommendation;status\n"
          'T;2026-01-01;"{""start_offset"": -3600}";later;bad\n')
    OuraParser(session).parse_directory(str(tmp_path))
    session.expire_all()
    (s,) = rows(session, models.Sleep)
    assert (s.optimal_bedtime, s.recommendation, s.status) == (
        {"start_offset": -3600}, "later", "bad")
    assert (s.score, s.average_spo2) == (80, 97.5)

def test_one_day_given_twice_in_a_lone_partner_file_keeps_the_last_row(session, tmp_path):
    """A day spelled two ways is two rows of the upsert; the later one wins
    whole, id too, also when the file goes in without its main file."""
    write(tmp_path / "dailystress.csv",
          "id;day;stress_high\nX1;2024-01-05;10\nX2;Jan 5 2024;20\n")
    OuraParser(session).parse_directory(str(tmp_path))
    assert [(r.id, r.stress_high) for r in rows(session, models.Readiness)] == [("X2", 20)]


def test_the_merged_column_lists_cover_every_column():
    from backend.src.ingestion.manager import MERGED
    for model, parts in MERGED.items():
        cols = [c for part in parts.values() for c in part]
        assert len(cols) == len(set(cols))
        assert sorted(cols + ["day", "id"]) == sorted(model.__table__.columns.keys())


def test_a_daytimestress_file_the_database_turns_down_is_named(session, tmp_path):
    """process_stress rolled back a failed commit and returned, so the import
    answered success and daytimestress.csv was never named as failed. Now
    the failure reaches the error, and the stored readings stay."""
    for name in ("dailyactivity.csv", "daytimestress.csv"):
        write(tmp_path / name, GOOD_GROUPS[name])
    OuraParser(session).parse_directory(str(tmp_path))
    session.execute(sa_text(
        "CREATE TRIGGER no_stress BEFORE UPDATE OF stress ON activity "
        "BEGIN SELECT RAISE(ABORT, 'turned down'); END"))
    session.commit()
    write(tmp_path / "daytimestress.csv",
          "timestamp;stress_value;recovery_value\n2026-01-01T13:00:00;90;0\n")
    with pytest.raises(IngestionError) as err:
        OuraParser(session).parse_directory(str(tmp_path))
    assert list(err.value.failures) == ["daytimestress.csv"]
    session.expire_all()
    assert [a.stress for a in rows(session, models.Activity)] == [STRESS]


def test_the_error_carries_no_file_bytes_and_stays_short(session, tmp_path):
    """The error named each failure by its repr, and a UnicodeDecodeError's
    repr holds the chunk it could not decode: on a long heart-rate file,
    thousands of characters of health data, sent back as the HTTP 500
    detail. Now each failure is its type and message, cut to 200
    characters."""
    rows_ = "".join(f"2026-01-01T{h:02d}:{m:02d}:00;6{m % 10};rest\n"
                    for h in range(24) for m in range(60))
    (tmp_path / "heartrate.csv").write_bytes(
        b"timestamp;bpm;source\n" + rows_.encode() + b"\xff\n")
    with pytest.raises(IngestionError) as err:
        OuraParser(session).parse_directory(str(tmp_path))
    text = str(err.value)
    assert "heartrate.csv: UnicodeDecodeError: 'utf-8' codec can't decode" in text
    assert "rest" not in text and "2026-01-01T" not in text
    long = IngestionError({"a.csv": ValueError("x" * 5000)})
    assert len(str(long)) < 300


def test_a_processor_that_fails_midway_leaves_nothing_pending(session, tmp_path, monkeypatch):
    """A processor that raised after adding rows to the session left them
    pending; the next file's query flushed them in with its own."""
    from backend.src.ingestion.processors.activity import ActivityProcessor

    def broken(self, df):
        self.session.add(models.Activity(id="half", day=date(2026, 5, 5)))
        raise RuntimeError("stress went wrong")

    monkeypatch.setattr(ActivityProcessor, "process_stress", broken)
    write(tmp_path / "daytimestress.csv", "timestamp;stress_value\n2026-05-05T10:00:00;20\n")
    write(tmp_path / "heartrate.csv", "timestamp;bpm;source\n2026-01-01T01:00:00;60;rest\n")
    with pytest.raises(Exception, match="daytimestress.csv"):
        OuraParser(session).parse_directory(str(tmp_path))
    assert [h.bpm for h in rows(session, models.HeartRate)] == [60]
    assert rows(session, models.Activity) == []
