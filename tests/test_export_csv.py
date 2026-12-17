"""decode_events export: CSV shape, and that the backend's OuraParser
ingests the result unchanged (the contract between ringlink and the app)."""
from __future__ import annotations

import csv
import zipfile

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

import decode_events as de
from backend.src import models
from backend.src.ingestion.manager import OuraParser
from conftest import inner_record, sleep_period_payload, time_sync_payload, write_events

T0 = 1_780_000_000 - (1_780_000_000 % 256)
R0 = 10_000                      # ring_time of the 0x42 anchor
EPOCHS = 420                     # 3.5 h of 30 s sleep periods -> long_sleep
TICKS_PER_EPOCH = 300            # 30 s at 100 ms/tick
HRV_EVERY = 10                   # one 0x5d pair per 5 min
TEMP_EVERY = 20                  # one 0x46 per 10 min

EXPECTED_HEADERS = {
    "heartrate.csv": ["timestamp", "bpm", "source"],
    "temperature.csv": ["timestamp", "skin_temp"],
    "ringbatterylevel.csv": ["timestamp", "level", "charging", "in_charger"],
    "dailysleep.csv": ["id", "day", "score", "timestamp", "contributors",
                       "recommendation", "status"],
    "dailyreadiness.csv": ["id", "day", "score", "temperature_deviation",
                           "temperature_trend_deviation", "contributors"],
    "dailyresilience.csv": ["id", "day", "level", "contributors"],
    "dailyactivity.csv": [
        "id", "day", "score", "steps", "total_calories", "active_calories",
        "average_met_minutes", "equivalent_walking_distance", "contributors",
        "class_5_min", "met", "high_activity_met_minutes", "high_activity_time",
        "inactivity_alerts", "low_activity_met_minutes", "low_activity_time",
        "medium_activity_met_minutes", "medium_activity_time", "meters_to_target",
        "non_wear_time", "resting_time", "sedentary_met_minutes", "sedentary_time",
        "target_calories", "target_meters"],
}
SLEEPMODEL_COLUMNS = 29


def synthetic_night(tmp_path):
    host = T0 + EPOCHS * 30 + 60  # one drain a minute after waking
    rows = [(host, inner_record(0x42, R0, time_sync_payload(T0)))]
    for i in range(EPOCHS):
        rt = R0 + i * TICKS_PER_EPOCH
        rows.append((host, inner_record(0x6A, rt, sleep_period_payload(55, 14.0, 1.0, 0, 1))))
        if i % HRV_EVERY == 0:
            rows.append((host, inner_record(0x5D, rt, bytes([54, 45]))))
        if i % TEMP_EVERY == 0:
            rows.append((host, inner_record(0x46, rt, bytes([0x16, 0x0D, 0x16, 0x0D]))))
        if i % 2 == 0:  # 0x50: activity class + one MET*10 byte per minute
            rows.append((host, inner_record(0x50, rt, bytes([1, 10]))))
    return write_events(tmp_path / "events.jsonl", rows)


@pytest.fixture
def exported(tmp_path, monkeypatch, ring_analysis_tmp):
    out = tmp_path / "export" / "oura-export"
    monkeypatch.setattr(de, "HERE", tmp_path)
    monkeypatch.setattr(de, "EXPORT_DIR", out)
    monkeypatch.setattr(de, "EXPORT_ZIP", tmp_path / "export" / "oura_export_ring.zip")
    de.cmd_export(synthetic_night(tmp_path), min_temp_c=20)
    return out


def read(path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.reader(f, delimiter=";"))


def test_export_writes_every_file_with_the_oura_header(exported):
    for name, header in EXPECTED_HEADERS.items():
        assert read(exported / name)[0] == header, name
    rows = read(exported / "sleepmodel.csv")
    assert len(rows[0]) == SLEEPMODEL_COLUMNS
    assert all(len(r) == len(rows[0]) for r in rows[1:])


def test_export_row_counts_and_values(exported):
    hr = read(exported / "heartrate.csv")[1:]
    temp = read(exported / "temperature.csv")[1:]
    assert len(hr) == EPOCHS // HRV_EVERY
    assert {r[1] for r in hr} == {"54"} and {r[2] for r in hr} == {"rest"}
    assert len(temp) == EPOCHS // TEMP_EVERY
    assert {r[1] for r in temp} == {"92.3"}  # 33.50 C exported in Fahrenheit
    assert len(read(exported / "sleepmodel.csv")) == 2
    assert len(read(exported / "dailysleep.csv")) == 2
    assert len(read(exported / "dailyreadiness.csv")) == 2
    assert len(read(exported / "dailyresilience.csv")) == 1  # needs 3 nights


def test_export_zip_layout(exported):
    with zipfile.ZipFile(exported.parent / "oura_export_ring.zip") as z:
        names = set(z.namelist())
    assert {f"oura-export/{n}" for n in EXPECTED_HEADERS} | {"oura-export/sleepmodel.csv"} == names


def test_backend_parser_ingests_the_export(exported):
    engine = create_engine("sqlite://")
    models.Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        OuraParser(session).parse_zip(str(exported.parent / "oura_export_ring.zip"))
        count = lambda m: session.scalar(select(func.count()).select_from(m))
        assert count(models.SleepSession) == 1
        assert count(models.Sleep) == 1
        assert count(models.Readiness) == 1
        assert count(models.HeartRate) == EPOCHS // HRV_EVERY
        assert count(models.Temperature) == EPOCHS // TEMP_EVERY
        assert count(models.Activity) >= 1
        s = session.scalars(select(models.SleepSession)).one()
        assert s.type == "long_sleep"
        assert s.average_hrv == 45
        assert {x["value"] for x in s.hrv_data} - {None} == {45}
        epochs = s.time_in_bed // 30
        assert epochs == EPOCHS  # one per 0x6a frame
        assert len(s.sleep_phase_30_sec) == epochs
        assert len(s.sleep_phase_5_min) == -(-epochs // 10)
        day = session.scalars(select(models.Sleep)).one()
        assert set(day.contributors) == {"total_sleep", "efficiency", "restfulness",
                                         "rem_sleep", "deep_sleep", "latency", "timing"}
    finally:
        session.close()
