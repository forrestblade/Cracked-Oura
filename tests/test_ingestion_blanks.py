"""A blank or unreadable cell in a column the table needs: the row is left
out (and counted per file in OuraParser.skipped) or given a default, and
the rest of the file still goes in.

A blank cell reaches the processors two ways: an empty field between two
semicolons is "", and a row cut short is padded with None, which pandas 3
turns into NaN. Each case below tries both where the column allows it."""
from __future__ import annotations

from datetime import date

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


def ingest(session, folder, files: dict[str, str]) -> OuraParser:
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    parser = OuraParser(session)
    parser.parse_directory(str(folder))
    return parser


def rows(session, model):
    return session.execute(select(model)).scalars().all()


def stamp(minutes: int) -> str:
    return f"2026-01-01T00:{minutes:02d}:00+00:00"


# --- counting ------------------------------------------------------------------

def test_a_clean_file_skips_nothing(session, tmp_path):
    parser = ingest(session, tmp_path, {
        "heartrate.csv": f"timestamp;bpm;source\n{stamp(0)};60;awake\n"})
    assert parser.skipped == {}


def test_rows_left_out_are_counted_per_file(session, tmp_path):
    parser = ingest(session, tmp_path, {
        "heartrate.csv": "timestamp;bpm;source\n"
                         f"{stamp(0)};60;awake\n"
                         f"{stamp(5)};;awake\n"        # no bpm
                         "not a time;61;awake\n",      # no timestamp
        "dailyreadiness.csv": "id;day;score\nr1;2026-01-01;80\nr2;;81\n",
        "daytimestress.csv": "timestamp;stress_value;recovery_value\n"
                             f"{stamp(0)};10;20\nnot a time;11;21\n",
    })
    assert parser.skipped == {
        "heartrate.csv": 2, "dailyreadiness.csv": 1, "daytimestress.csv": 1}
    assert len(rows(session, models.HeartRate)) == 1
    assert len(rows(session, models.Readiness)) == 1


def test_the_count_is_for_the_last_import_only(session, tmp_path):
    parser = OuraParser(session)
    (tmp_path / "heartrate.csv").write_text(
        f"timestamp;bpm;source\n{stamp(0)};60;awake\n{stamp(5)};;awake\n")
    parser.parse_directory(str(tmp_path))
    parser.parse_directory(str(tmp_path))
    assert parser.skipped == {"heartrate.csv": 1}


# --- heartrate.csv: source ---------------------------------------------------------

def test_heart_rate_without_a_source_keeps_the_beat(session, tmp_path):
    """Default: a blank source is stored as "", as a file without the
    column already was; the beat itself is real."""
    parser = ingest(session, tmp_path, {
        "heartrate.csv": "timestamp;bpm;source\n"
                         f"{stamp(0)};60;awake\n"
                         f"{stamp(5)};61;\n"           # empty field
                         f"{stamp(10)};62\n"})         # row cut short: NaN
    got = {(r.bpm, r.source) for r in rows(session, models.HeartRate)}
    assert got == {(60, "awake"), (61, ""), (62, "")}
    assert parser.skipped == {}


# --- temperature.csv: skin_temp ------------------------------------------------

def test_a_temperature_row_without_a_reading_is_left_out(session, tmp_path):
    """Skip: the reading is all the row holds."""
    parser = ingest(session, tmp_path, {
        "temperature.csv": "timestamp;skin_temp\n"
                           f"{stamp(0)};33.1\n"
                           f"{stamp(5)};\n"            # empty field
                           f"{stamp(10)}\n"            # row cut short: NaN
                           f"{stamp(15)};33.4\n"})
    assert [r.skin_temp for r in rows(session, models.Temperature)] == [33.1, 33.4]
    assert parser.skipped == {"temperature.csv": 2}


# --- ringbatterylevel.csv: level -----------------------------------------------

def test_a_battery_row_without_a_level_is_left_out(session, tmp_path):
    """Skip: a made-up level would draw a false battery curve."""
    parser = ingest(session, tmp_path, {
        "ringbatterylevel.csv": "timestamp;level;charging;in_charger\n"
                                f"{stamp(0)};80;0;0\n"
                                f"{stamp(5)};;1;1\n"   # empty field
                                f"{stamp(10)}\n"       # row cut short
                                f"{stamp(15)};79;1;0\n"})
    got = [(r.level, r.charging, r.in_charger)
           for r in rows(session, models.RingBattery)]
    assert got == [(80, False, False), (79, True, False)]
    assert parser.skipped == {"ringbatterylevel.csv": 2}


# --- workout.csv and session.csv: day ------------------------------------------

WORKOUT_HEAD = ("id;activity;calories;day;distance;end_datetime;intensity;"
                "label;source;start_datetime\n")


def test_a_workout_without_a_day_takes_its_start_date(session, tmp_path):
    """Default: the local date of start_datetime; skip when that is
    blank too."""
    parser = ingest(session, tmp_path, {"workout.csv": WORKOUT_HEAD
        + "w1;walking;100;2026-01-01;1000;2026-01-01T10:30:00+00:00;easy;;manual;2026-01-01T10:00:00+00:00\n"
        # evening in New York: the UTC date would be the 3rd
        + "w2;cycling;200;;5000;2026-01-02T23:00:00-05:00;hard;;manual;2026-01-02T22:00:00-05:00\n"
        + "w3;running;300;;3000;;easy;;manual;\n"})
    got = {r.id: r.day for r in rows(session, models.Workout)}
    assert got == {"w1": date(2026, 1, 1), "w2": date(2026, 1, 2)}
    assert parser.skipped == {"workout.csv": 1}


def test_a_session_without_a_day_takes_its_start_date(session, tmp_path):
    parser = ingest(session, tmp_path, {"session.csv":
        "id;day;start_datetime;end_datetime;type;mood\n"
        "s1;2026-01-01;2026-01-01T10:00:00+00:00;2026-01-01T10:10:00+00:00;breathing;good\n"
        "s2;;2026-01-02T22:00:00-05:00;2026-01-02T22:10:00-05:00;breathing;good\n"
        "s3;;;;breathing;good\n"
        "s4\n"})                                        # row cut short
    got = {r.id: r.day for r in rows(session, models.Meditation)}
    assert got == {"s1": date(2026, 1, 1), "s2": date(2026, 1, 2)}
    assert parser.skipped == {"session.csv": 2}


# --- sleepmodel.csv: day ---------------------------------------------------------

def test_a_sleep_session_without_a_day_is_left_out(session, tmp_path):
    """Skip: Oura gives a night the day it belongs to, which a bedtime
    alone does not tell (a night that starts after midnight)."""
    parser = ingest(session, tmp_path, {"sleepmodel.csv":
        "id;day;bedtime_start;bedtime_end;type\n"
        "z1;2026-01-01;2026-01-01T00:00:00+00:00;2026-01-01T07:00:00+00:00;long_sleep\n"
        "z2;;2026-01-02T00:00:00+00:00;2026-01-02T07:00:00+00:00;long_sleep\n"
        "z3;someday;2026-01-03T00:00:00+00:00;2026-01-03T07:00:00+00:00;long_sleep\n"
        "z4;2026-01-04;2026-01-04T00:00:00+00:00;2026-01-04T07:00:00+00:00;long_sleep\n"})
    got = {r.id: r.day for r in rows(session, models.SleepSession)}
    assert got == {"z1": date(2026, 1, 1), "z4": date(2026, 1, 4)}
    assert parser.skipped == {"sleepmodel.csv": 2}


# --- dailycardiovascularage.csv: day -------------------------------------------

def test_a_cardiovascular_age_without_a_day_is_left_out(session, tmp_path):
    """Skip: the day is the row's key and nothing else in it dates it."""
    parser = ingest(session, tmp_path, {"dailycardiovascularage.csv":
        "id;day;vascular_age\n"
        "c1;2026-01-01;30\n"
        "c2;;31\n"
        "c3\n"                                          # row cut short
        "c4;2026-01-04;32\n"})
    got = {r.day: r.vascular_age for r in rows(session, models.CardiovascularAge)}
    assert got == {date(2026, 1, 1): 30, date(2026, 1, 4): 32}
    assert parser.skipped == {"dailycardiovascularage.csv": 2}
