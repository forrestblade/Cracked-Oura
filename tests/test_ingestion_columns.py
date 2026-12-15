"""Every column each processor maps: one full row per export file, and
every model column checked. The other ingestion tests check a few fields
each; dropping any of the rest (reading the wrong CSV column, or none)
passed them all."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.src import models
from backend.src.ingestion.manager import OuraParser


def q(obj) -> str:
    """A JSON cell as Oura writes it: quoted, inner quotes doubled."""
    return '"' + json.dumps(obj).replace('"', '""') + '"'


def write_csv(folder, name, cells: dict[str, str]):
    (folder / name).write_text(";".join(cells) + "\n" + ";".join(cells.values()) + "\n",
                               encoding="utf-8")


def ingest(tmp_path, files: dict[str, dict[str, str]]):
    for name, cells in files.items():
        write_csv(tmp_path, name, cells)
    engine = create_engine("sqlite://")
    models.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    OuraParser(session).parse_directory(str(tmp_path))
    return session


def only(session, model):
    (row,) = session.execute(select(model)).scalars().all()
    return row


def check(row, expected: dict, skip=frozenset()):
    # Every column of the table is listed, so a new column needs a check here.
    assert set(expected) | set(skip) == {c.name for c in row.__table__.columns}
    got = {k: getattr(row, k) for k in expected}
    assert got == expected


D1 = date(2026, 1, 1)
MIDNIGHT = "2026-01-01T00:00:00"


def test_dailyactivity_columns(tmp_path):
    ints = ["score", "steps", "total_calories", "active_calories",
            "equivalent_walking_distance", "high_activity_met_minutes",
            "high_activity_time", "inactivity_alerts", "low_activity_met_minutes",
            "low_activity_time", "medium_activity_met_minutes", "medium_activity_time",
            "meters_to_target", "non_wear_time", "resting_time", "sedentary_met_minutes",
            "sedentary_time", "target_calories", "target_meters"]
    values = {c: str(101 + i) for i, c in enumerate(ints)}
    cells = {"id": "ACT", "day": "2026-01-01", **values,
             "average_met_minutes": "1.75",
             "contributors": q({"stay_active": 81}),
             "class_5_min": "012",
             "met": q({"interval": 60, "items": [1.5, 2.5]})}
    s = ingest(tmp_path, {"dailyactivity.csv": cells})
    check(only(s, models.Activity), {
        "id": "ACT", "day": D1, **{c: int(v) for c, v in values.items()},
        "average_met": 1.75, "contributors": {"stay_active": 81},
        "class_5_min": [{"timestamp": MIDNIGHT, "value": 0},
                        {"timestamp": "2026-01-01T00:05:00", "value": 1},
                        {"timestamp": "2026-01-01T00:10:00", "value": 2}],
        "met": [{"timestamp": MIDNIGHT, "value": 1.5},
                {"timestamp": "2026-01-01T00:01:00", "value": 2.5}],
    }, skip={"stress"})


def test_workout_session_tag_battery_config_and_cardio_age_columns(tmp_path):
    s = ingest(tmp_path, {
        "workout.csv": {"id": "W", "day": "2026-01-01",
                        "start_datetime": "2026-01-01T07:00:00",
                        "end_datetime": "2026-01-01T07:30:00", "activity": "running",
                        "calories": "300.5", "distance": "5000", "intensity": "hard",
                        "label": "tempo", "source": "manual"},
        "session.csv": {"id": "M", "day": "2026-01-01",
                        "start_datetime": "2026-01-01T12:00:00",
                        "end_datetime": "2026-01-01T12:10:00", "type": "breathing",
                        "mood": "good"},
        "enhancedtag.csv": {"id": "G", "start_time": "2026-01-01T20:00:00",
                            "end_time": "2026-01-01T21:00:00", "tag_type_code": "coffee",
                            "comment": "late"},
        "ringbatterylevel.csv": {"timestamp": "2026-01-01T08:00:00", "level": "87",
                                 "charging": "0", "in_charger": "1"},
        "ringconfiguration.csv": {"id": "C", "firmware_version": "2.9.1", "size": "9",
                                  "color": "black", "hardware_type": "gen4"},
        "dailycardiovascularage.csv": {"id": "V", "day": "2026-01-01",
                                       "vascular_age": "33"},
    })
    check(only(s, models.Workout), {
        "id": "W", "day": D1, "start_time": datetime(2026, 1, 1, 7),
        "end_time": datetime(2026, 1, 1, 7, 30), "activity": "running",
        "calories": 300.5, "distance": 5000.0, "intensity": "hard",
        "label": "tempo", "source": "manual"})
    check(only(s, models.Meditation), {
        "id": "M", "day": D1, "start_time": datetime(2026, 1, 1, 12),
        "end_time": datetime(2026, 1, 1, 12, 10), "type": "breathing", "mood": "good"})
    check(only(s, models.Tag), {
        "id": "G", "start_time": datetime(2026, 1, 1, 20),
        "end_time": datetime(2026, 1, 1, 21), "tag_type_code": "coffee",
        "comment": "late"})
    check(only(s, models.RingBattery), {
        "timestamp": datetime(2026, 1, 1, 8), "level": 87, "charging": False,
        "in_charger": True})
    check(only(s, models.RingConfiguration), {
        "id": "C", "firmware_version": "2.9.1", "size": 9, "color": "black",
        "hardware_type": "gen4"})
    check(only(s, models.CardiovascularAge), {"id": "V", "day": D1, "vascular_age": 33})


def test_readiness_stress_and_resilience_columns(tmp_path):
    s = ingest(tmp_path, {
        "dailyreadiness.csv": {"id": "R", "day": "2026-01-01", "score": "75",
                               "temperature_deviation": "-0.2",
                               "temperature_trend_deviation": "0.3",
                               "contributors": q({"hrv_balance": 80})},
        "dailystress.csv": {"id": "X", "day": "2026-01-01", "stress_high": "3600",
                            "recovery_high": "1800", "day_summary": "normal"},
        "dailyresilience.csv": {"id": "Z", "day": "2026-01-01", "level": "solid",
                                "contributors": q({"sleep_recovery": 60,
                                                   "daytime_recovery": 50,
                                                   "stress": 40})},
    })
    check(only(s, models.Readiness), {
        "id": "R", "day": D1, "score": 75, "temperature_deviation": -0.2,
        "temperature_trend_deviation": 0.3, "contributors": {"hrv_balance": 80},
        "stress_high": 3600, "recovery_high": 1800, "day_summary": "normal"})
    check(only(s, models.Resilience), {
        "id": "Z", "day": D1, "level": "solid", "sleep_recovery": 60.0,
        "daytime_recovery": 50.0, "stress": 40.0})


def test_dailysleep_columns(tmp_path):
    s = ingest(tmp_path, {
        "dailysleep.csv": {"id": "S", "day": "2026-01-01", "score": "80",
                           "contributors": q({"deep_sleep": 50}),
                           "optimal_bedtime": q({"start_offset": -3600})},
        "sleeptime.csv": {"id": "T", "day": "2026-01-01", "recommendation": "earlier",
                          "status": "ok"},
        "dailyspo2.csv": {"id": "O", "day": "2026-01-01",
                          "spo2_percentage": q({"average": 96.5}),
                          "breathing_disturbance_index": "3"},
    })
    check(only(s, models.Sleep), {
        "id": "S", "day": D1, "score": 80, "contributors": {"deep_sleep": 50},
        "optimal_bedtime": {"start_offset": -3600}, "recommendation": "earlier",
        "status": "ok", "average_spo2": 96.5, "breathing_disturbance_index": 3})


def seq(start: str, step_s: int, values):
    t0 = datetime.fromisoformat(start)
    return [{"timestamp": (t0 + timedelta(seconds=i * step_s)).isoformat(), "value": v}
            for i, v in enumerate(values)]


def test_sleepmodel_columns(tmp_path):
    bed = "2026-01-01T23:00:00"
    ints = ["efficiency", "latency", "total_sleep_duration", "deep_sleep_duration",
            "rem_sleep_duration", "light_sleep_duration", "awake_time", "average_hrv",
            "lowest_heart_rate", "period", "restless_periods", "sleep_score_delta",
            "time_in_bed"]
    values = {c: str(201 + i) for i, c in enumerate(ints)}
    cells = {"id": "SS", "day": "2026-01-02", "bedtime_start": bed,
             "bedtime_end": "2026-01-02T07:00:00", "type": "long_sleep", **values,
             "average_heart_rate": "52.5", "average_breath": "14.5",
             "sleep_phase_5_min": "41", "sleep_phase_30_sec": "432",
             "movement_30_sec": "1234", "low_battery_alert": "1",
             "sleep_algorithm_version": "v2",
             "heart_rate": q({"interval": 300, "items": [55, 54]}),
             "hrv": q({"interval": 300, "items": [40, 41]}),
             "readiness": q({"score": 77}), "readiness_score_delta": "1.5"}
    s = ingest(tmp_path, {"sleepmodel.csv": cells})
    end = datetime(2026, 1, 2, 7)
    check(only(s, models.SleepSession), {
        "id": "SS", "day": date(2026, 1, 2), "start_time": datetime(2026, 1, 1, 23),
        "bedtime_start": datetime(2026, 1, 1, 23), "end_time": end, "bedtime_end": end,
        "type": "long_sleep", **{c: int(v) for c, v in values.items()},
        "average_heart_rate": 52.5, "average_breath": 14.5,
        "sleep_phase_5_min": seq(bed, 300, [4, 1]),
        "sleep_phase_30_sec": seq(bed, 30, [4, 3, 2]),
        "movement_30_sec": seq(bed, 30, [1, 2, 3, 4]),
        "low_battery_alert": True, "sleep_algorithm_version": "v2",
        "hr_data": seq(bed, 300, [55, 54]), "hrv_data": seq(bed, 300, [40, 41]),
        "readiness": {"score": 77}, "readiness_score_delta": 1.5})
