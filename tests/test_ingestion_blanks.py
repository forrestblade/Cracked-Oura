"""A blank or unreadable cell in a column the table needs: the row is left
out (and counted per file in OuraParser.skipped) or given a default, and
the rest of the file still goes in.

A blank cell reaches the processors two ways: an empty field between two
semicolons is "", and a row cut short is padded with None, which pandas 3
turns into NaN. Each case below tries both where the column allows it."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.src import models
from backend.src.ingestion.manager import IngestionError, OuraParser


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



def test_activity_rows_without_a_day_are_each_rescued_or_counted(session, tmp_path):
    """Rows were de-duplicated on the raw day before a blank day was taken
    from the timestamp or the row was left out, so blank-day rows collapsed
    into the last one: the others were neither stored nor counted. Now
    each one is rescued or counted, and a day given twice keeps its last
    row."""
    parser = ingest(session, tmp_path, {
        "dailyactivity.csv": "id;day;timestamp;score\n"
                             "a1;2026-01-01;;70\n"
                             "a2;;2026-01-02T08:00:00+00:00;71\n"
                             "a3;;2026-01-03T08:00:00+00:00;72\n"
                             "a4;;;73\n"
                             "a5;;2026-01-01T09:00:00+00:00;74\n"})
    got = {r.day: (r.id, r.score) for r in rows(session, models.Activity)}
    assert got == {date(2026, 1, 1): ("a5", 74), date(2026, 1, 2): ("a2", 71),
                   date(2026, 1, 3): ("a3", 72)}
    assert parser.skipped == {"dailyactivity.csv": 1}


@pytest.mark.parametrize("name", ["dailyreadiness.csv", "dailystress.csv"])
def test_readiness_rows_without_a_day_are_each_counted(session, tmp_path, name):
    parser = ingest(session, tmp_path, {
        name: "id;day;score;stress_high\nr1;2026-01-01;80;1\nr2;;81;2\nr3;;82;3\n"
              "r4;2026-01-01;83;4\n"})
    assert [(r.id, r.day) for r in rows(session, models.Readiness)] == [
        ("r4", date(2026, 1, 1))]
    assert parser.skipped == {name: 2}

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


def test_a_number_too_big_for_sqlite_is_unreadable_not_a_failed_file(session, tmp_path):
    """A 40-digit period (a sleep stage string in the wrong column) is
    unreadable: stored as NULL like "x", and the rest of the row and file
    still go in."""
    big = "4411443434411312211424122411342233243233"
    parser = ingest(session, tmp_path, {"sleepmodel.csv":
        "id;day;bedtime_start;period;time_in_bed\n"
        f"z1;2026-01-01;2026-01-01T00:00:00+00:00;{big};28800\n"
        "z2;2026-01-02;2026-01-02T00:00:00+00:00;1;27000\n"})
    got = {r.id: (r.period, r.time_in_bed) for r in rows(session, models.SleepSession)}
    assert got == {"z1": (None, 28800), "z2": (1, 27000)}
    assert parser.skipped == {}


def test_a_right_aligned_file_with_a_misfit_row_goes_in(session, tmp_path):
    """Oura's right-aligned dailyactivity.csv and sleepmodel.csv: a later row
    longer than the first one failed the whole file. A full-length row goes
    in as it is; a row that fits neither way is left out and counted."""
    parser = ingest(session, tmp_path, {
        "dailyactivity.csv": "id;contributors;day;score;steps\n"
                             "2026-01-01;80;100\n"
                             "a2;;2026-01-02;81;200\n"
                             "x;2026-01-03;82;300\n",
        "sleepmodel.csv": "id;day;bedtime_start;time_in_bed\n"
                          "2026-01-01;2026-01-01T00:00:00+00:00;28800\n"
                          "z2;2026-01-02;2026-01-02T00:00:00+00:00;27000\n"
                          "z3;2026-01-03;2026-01-03T00:00:00+00:00;1;x\n"})
    got = {r.day: (r.score, r.steps) for r in rows(session, models.Activity)}
    assert got == {date(2026, 1, 1): (80, 100), date(2026, 1, 2): (81, 200)}
    got = {r.day: r.time_in_bed for r in rows(session, models.SleepSession)}
    assert got == {date(2026, 1, 1): 28800, date(2026, 1, 2): 27000}
    assert parser.skipped == {"dailyactivity.csv": 1, "sleepmodel.csv": 1}



CUT_FIRST_ROW = {
    "dailyactivity.csv": ("id;contributors;day;score;steps\n2026-01-01;80\n", "2026-01-0{d};8{d};{d}00\n",
                          models.Activity),
    "sleepmodel.csv": ("id;contributors;day;bedtime_start;time_in_bed\n2026-01-01;x\n",
                       "2026-01-0{d};2026-01-0{d}T00:00:00+00:00;2{d}000\n", models.SleepSession),
}


@pytest.mark.parametrize("name", list(CUT_FIRST_ROW))
def test_a_right_aligned_file_whose_cut_first_row_misfits_most_rows_fails(session, tmp_path, name):
    """A first row cut short made every normal row a misfit: nothing stored,
    every row counted, and the import answered success. Now the file is
    named as failed and nothing of it is kept."""
    head, line, model = CUT_FIRST_ROW[name]
    with pytest.raises(IngestionError) as err:
        ingest(session, tmp_path, {name: head + "".join(line.format(d=d) for d in range(2, 6))})
    assert list(err.value.failures) == [name]
    assert "4 of 5 rows" in str(err.value)
    assert rows(session, model) == []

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


# --- every column of every file --------------------------------------------------

def j(obj) -> str:
    """A JSON cell as Oura writes it: quoted, inner quotes doubled."""
    return '"' + json.dumps(obj).replace('"', '""') + '"'


# One full row per file the parser reads; {i} makes each row's key its own.
FULL = {
    "dailyactivity.csv": {
        "id": "A{i}", "day": "{day}", "score": "80", "steps": "9000",
        "total_calories": "2500", "active_calories": "500",
        "average_met_minutes": "1.5", "equivalent_walking_distance": "7000",
        "contributors": j({"stay_active": 81}), "class_5_min": "012",
        "met": j({"interval": 60, "items": [1.5, 2.5]}),
        "high_activity_time": "60", "timestamp": "{ts}"},
    "dailysleep.csv": {
        "id": "S{i}", "day": "{day}", "score": "80",
        "contributors": j({"deep_sleep": 50}),
        "optimal_bedtime": j({"start_offset": -3600})},
    "sleeptime.csv": {"id": "T{i}", "day": "{day}", "recommendation": "earlier",
                      "status": "ok"},
    "dailyspo2.csv": {"id": "O{i}", "day": "{day}",
                      "spo2_percentage": j({"average": 96.5}),
                      "breathing_disturbance_index": "3"},
    "dailyreadiness.csv": {"id": "R{i}", "day": "{day}", "score": "75",
                           "temperature_deviation": "-0.2",
                           "contributors": j({"hrv_balance": 80})},
    "dailystress.csv": {"id": "X{i}", "day": "{day}", "stress_high": "3600",
                        "recovery_high": "1800", "day_summary": "normal"},
    "dailyresilience.csv": {"id": "Z{i}", "day": "{day}", "level": "solid",
                            "contributors": j({"sleep_recovery": 60})},
    "daytimestress.csv": {"timestamp": "{ts}", "stress_value": "10",
                          "recovery_value": "20"},
    "sleepmodel.csv": {
        "id": "SS{i}", "day": "{day}", "bedtime_start": "{ts}", "bedtime_end": "{ts}",
        "type": "long_sleep", "efficiency": "90", "average_heart_rate": "52.5",
        "sleep_phase_5_min": "41", "low_battery_alert": "1",
        "heart_rate": j({"interval": 300, "items": [55, 54]}),
        "readiness": j({"score": 77})},
    "workout.csv": {"id": "W{i}", "day": "{day}", "start_datetime": "{ts}",
                    "end_datetime": "{ts}", "activity": "running", "calories": "300.5",
                    "distance": "5000", "intensity": "hard", "label": "tempo",
                    "source": "manual"},
    "session.csv": {"id": "M{i}", "day": "{day}", "start_datetime": "{ts}",
                    "end_datetime": "{ts}", "type": "breathing", "mood": "good"},
    "heartrate.csv": {"timestamp": "{ts}", "bpm": "60", "source": "awake"},
    "temperature.csv": {"timestamp": "{ts}", "skin_temp": "33.1"},
    "ringconfiguration.csv": {"id": "C{i}", "firmware_version": "2.9.1", "size": "9",
                              "color": "black", "hardware_type": "gen4"},
    "enhancedtag.csv": {"id": "G{i}", "start_time": "{ts}", "end_time": "{ts}",
                        "tag_type_code": "coffee", "comment": "late"},
    "dailycardiovascularage.csv": {"id": "V{i}", "day": "{day}", "vascular_age": "33"},
    "ringbatterylevel.csv": {"timestamp": "{ts}", "level": "87", "charging": "0",
                             "in_charger": "1"},
}


@pytest.mark.parametrize("name", sorted(FULL))
def test_no_blank_cell_fails_a_file(session, tmp_path, name):
    """A full row, then for every column a row with that cell empty and a
    row cut short just before it: the file always goes in, and the full
    row with it."""
    cells = FULL[name]
    cols = list(cells)
    lines = [";".join(cols)]

    def row(i: int, blank=None, cut=None) -> str:
        day = (date(2026, 1, 1) + timedelta(days=i)).isoformat()
        ts = (datetime(2026, 1, 1, tzinfo=timezone.utc)
              + timedelta(minutes=i)).isoformat()
        vals = ["" if c == blank else
                v.replace("{i}", str(i)).replace("{day}", day).replace("{ts}", ts)
                for c, v in cells.items()]
        return ";".join(vals[:cut] if cut is not None else vals)

    lines.append(row(0))
    for k, c in enumerate(cols):
        lines.append(row(1 + 2 * k, blank=c))
        if k:
            lines.append(row(2 + 2 * k, cut=k))
    (tmp_path / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    parser = OuraParser(session)
    parser.parse_directory(str(tmp_path))   # IngestionError names a failed file
    table = {
        "dailysleep.csv": models.Sleep, "sleeptime.csv": models.Sleep,
        "dailyspo2.csv": models.Sleep, "dailyreadiness.csv": models.Readiness,
        "dailystress.csv": models.Readiness, "dailyresilience.csv": models.Resilience,
        "dailyactivity.csv": models.Activity, "daytimestress.csv": models.Activity,
        "sleepmodel.csv": models.SleepSession, "workout.csv": models.Workout,
        "session.csv": models.Meditation, "heartrate.csv": models.HeartRate,
        "temperature.csv": models.Temperature,
        "ringconfiguration.csv": models.RingConfiguration,
        "enhancedtag.csv": models.Tag,
        "dailycardiovascularage.csv": models.CardiovascularAge,
        "ringbatterylevel.csv": models.RingBattery,
    }[name]
    assert rows(session, table)
