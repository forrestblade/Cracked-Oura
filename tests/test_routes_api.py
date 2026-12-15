"""backend/src/api/routes.py: the advisor chat, dashboard config, one day's
data, the query picker's edge cases, the schema, and the manual tags and
workouts (with the workout calorie estimate)."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import warnings
from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.src.api import routes
from backend.src.models import (
    Activity, Base, CardiovascularAge, HeartRate, Meditation, Readiness,
    Resilience, RingBattery, RingConfiguration, Sleep, SleepSession, Tag,
    Temperature, Workout,
)

DAY = date(2026, 3, 10)
BEFORE = date(2026, 3, 9)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


# --- advisor chat ---------------------------------------------------------------

def test_chat_sends_the_history_and_the_new_message(monkeypatch):
    seen = []

    class Analyst:
        def chat(self, history):
            seen.append(history)
            return {"reply": "ok"}

    monkeypatch.setattr(routes, "DataAnalyst", Analyst)
    earlier = [{"role": "user", "content": "hi"},
               {"role": "assistant", "content": "hello"}]
    req = routes.ChatRequest(message="how did I sleep?", history=earlier)
    assert run(routes.chat(req)) == {"reply": "ok"}
    assert seen == [earlier + [{"role": "user", "content": "how did I sleep?"}]]


# --- dashboard config -------------------------------------------------------------

class FakeConfig:
    def __init__(self, config):
        self.config = config
        self.updates = []

    def get_config(self):
        return self.config

    def update_config(self, **kw):
        self.updates.append(kw)


def test_dashboard_without_a_saved_one_is_empty(monkeypatch):
    monkeypatch.setattr(routes, "config_manager", FakeConfig({"email": ""}))
    assert run(routes.get_dashboard_config()) == {
        "dashboards": [], "activeDashboardId": None}


def test_dashboard_save_keeps_every_field_sent(monkeypatch):
    cfg = FakeConfig({})
    monkeypatch.setattr(routes, "config_manager", cfg)
    req = routes.DashboardConfigRequest(
        dashboards=[{"id": "d1", "name": "Main", "widgets": [1], "layout": [2]}],
        activeDashboardId="d1", layout=[3], widgets=[4])
    assert run(routes.save_dashboard_config(req)) == {"message": "Dashboard saved"}
    assert cfg.updates == [{"dashboard": {
        "dashboards": [{"id": "d1", "name": "Main", "widgets": [1],
                        "layout": [2]}],
        "activeDashboardId": "d1", "layout": [3], "widgets": [4]}}]


def test_dashboard_save_leaves_out_what_was_not_sent(monkeypatch):
    cfg = FakeConfig({})
    monkeypatch.setattr(routes, "config_manager", cfg)
    run(routes.save_dashboard_config(
        routes.DashboardConfigRequest(activeDashboardId="d2")))
    assert cfg.updates == [{"dashboard": {"activeDashboardId": "d2"}}]


def test_dashboard_save_uses_no_deprecated_pydantic_call(monkeypatch):
    """Pydantic 2 deprecates .dict() (removed in 3). With deprecation
    warnings as errors, the old call fails the save with a 500."""
    cfg = FakeConfig({})
    monkeypatch.setattr(routes, "config_manager", cfg)
    req = routes.DashboardConfigRequest(
        dashboards=[{"id": "d1", "name": "Main", "widgets": [], "layout": []}])
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        assert run(routes.save_dashboard_config(req)) == {"message": "Dashboard saved"}
    assert cfg.updates[0]["dashboard"]["dashboards"][0]["id"] == "d1"

def test_response_schemas_load_without_deprecation_warnings():
    """Pydantic 2 deprecates the class-based Config (removed in 3); the
    schemas use model_config. A fresh interpreter imports them with
    deprecation warnings as errors."""
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c",
         "import backend.src.api.schemas"],
        cwd=root, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

# --- one day's data -------------------------------------------------------------------

@pytest.fixture
def two_days(db):
    """The day asked for and the day before it, one row of each kind per
    day, the samples and battery readings out of time order."""
    for d, tag in ((BEFORE, "b"), (DAY, "d")):
        db.add_all([
            Sleep(id=f"sleep-{tag}", day=d), Activity(id=f"act-{tag}", day=d),
            Readiness(id=f"ready-{tag}", day=d),
            Resilience(id=f"res-{tag}", day=d),
            CardiovascularAge(id=f"cv-{tag}", day=d),
            SleepSession(id=f"sess-{tag}", day=d),
            Workout(id=f"wo-{tag}", day=d), Meditation(id=f"med-{tag}", day=d),
        ])
    db.add_all([
        RingBattery(timestamp=datetime(2026, 3, 10, 18, 0), level=60,
                    charging=False, in_charger=False),
        RingBattery(timestamp=datetime(2026, 3, 10, 6, 0), level=90,
                    charging=False, in_charger=False),
        RingBattery(timestamp=datetime(2026, 3, 9, 23, 0), level=95,
                    charging=False, in_charger=False),
        RingBattery(timestamp=datetime(2026, 3, 10, 23, 59, 30), level=40,
                    charging=False, in_charger=False),
        HeartRate(timestamp=datetime(2026, 3, 10, 12, 0), bpm=70, source="awake"),
        HeartRate(timestamp=datetime(2026, 3, 10, 1, 0), bpm=50, source="rest"),
        HeartRate(timestamp=datetime(2026, 3, 9, 22, 0), bpm=58, source="rest"),
        Temperature(timestamp=datetime(2026, 3, 10, 3, 0), skin_temp=35.1),
        Temperature(timestamp=datetime(2026, 3, 11, 0, 0), skin_temp=34.0),
    ])
    db.commit()
    return db


def ids(rows):
    return [r.id for r in rows]


def test_day_returns_only_that_days_rows(two_days):
    out = run(routes.get_day_data("2026-03-10", db=two_days))
    assert out["date"] == DAY
    for key, prefix in (("sleep", "sleep"), ("activity", "act"),
                        ("readiness", "ready"), ("resilience", "res"),
                        ("cardiovascular_age", "cv")):
        assert out[key].id == f"{prefix}-d", key
    assert ids(out["sleep_sessions"]) == ["sess-d"]
    assert ids(out["workouts"]) == ["wo-d"]
    assert ids(out["meditation"]) == ["med-d"]
    assert "heart_rate" not in out and "temperature" not in out


def test_day_battery_covers_the_whole_day_in_time_order(two_days):
    out = run(routes.get_day_data("2026-03-10", db=two_days))
    assert [b.level for b in out["ring_battery"]] == [90, 60, 40]


def test_day_details_add_that_days_samples_in_time_order(two_days):
    out = run(routes.get_day_data("2026-03-10", include_details=True,
                                  db=two_days))
    assert [h.bpm for h in out["heart_rate"]] == [50, 70]
    assert [t.skin_temp for t in out["temperature"]] == [35.1]


def test_day_rows_fit_the_response_model(two_days):
    """The route returns database rows; FastAPI's response_model reads
    them by attribute (from_attributes). Calling the handler directly
    skips that step, so this does it the same way."""
    out = run(routes.get_day_data("2026-03-10", include_details=True,
                                  db=two_days))
    day = routes.DayDataResponse.model_validate(out)

    assert day.sleep is not None and day.sleep.day == DAY
    assert day.cardiovascular_age is not None
    assert [w.id for w in day.workouts] == ["wo-d"]
    assert [b.level for b in day.ring_battery] == [90, 60, 40]
    assert day.heart_rate is not None and [h.bpm for h in day.heart_rate] == [50, 70]
    assert day.temperature is not None and [t.skin_temp for t in day.temperature] == [35.1]

def test_day_with_a_bad_date_is_400(db):
    with pytest.raises(HTTPException) as e:
        run(routes.get_day_data("10-03-2026", db=db))
    assert e.value.status_code == 400


# --- /api/query edge cases -----------------------------------------------------------

def test_query_needs_a_field(db):
    with pytest.raises(HTTPException) as e:
        routes.query_data("sleep", None, None, db=db)
    assert e.value.status_code == 400 and "domain.field" in e.value.detail


def test_query_domain_and_field_ignore_case(db):
    db.add(Sleep(id="a", day=DAY, score=81))
    db.commit()
    assert routes.query_data("Sleep.Score", None, None, db=db) == [
        {"date": DAY, "value": 81}]


def test_query_sleep_sessions_are_the_nights_not_naps_or_rest(db):
    db.add_all([SleepSession(id="1", day=DAY, type="long_sleep", efficiency=90),
                SleepSession(id="2", day=DAY, type="rest", efficiency=10),
                SleepSession(id="3", day=DAY, type="sleep", efficiency=70),
                SleepSession(id="4", day=BEFORE, type="long_sleep",
                             efficiency=80)])
    db.commit()
    out = routes.query_data("sleep_session.efficiency", None, None, db=db)
    # by day, then "sleep" before "long_sleep" on the same day
    assert [r["value"] for r in out] == [80, 70, 90]


def test_query_ring_configuration_has_no_dates(db):
    db.add(RingConfiguration(id="r1", firmware_version="2.9.1"))
    db.commit()
    assert routes.query_data("ring_configuration.firmware_version", None, None,
                             db=db) == [{"date": None, "value": "2.9.1"}]


# --- schema ------------------------------------------------------------------------

def test_schema_lists_columns_without_the_id_and_marks_json():
    schema = routes.get_schema()
    names = {f["name"]: f for f in schema["sleep"]}
    assert "id" not in names
    assert names["contributors"]["is_json"] is True
    assert names["contributors"]["type"] == "json"
    assert names["score"]["is_json"] is False


# --- tags ------------------------------------------------------------------------------

def test_tag_is_saved_with_its_comment_and_a_point_in_time_end(db):
    req = routes.TagCreate(tag_type_code="tag_generic_caffeine",
                           comment="espresso",
                           start_time=datetime(2026, 3, 10, 9, 0))
    out = run(routes.create_tag(req, db=db))
    tag = db.get(Tag, out["id"])
    assert (tag.tag_type_code, tag.comment) == ("tag_generic_caffeine",
                                                "espresso")
    assert tag.end_time == tag.start_time == datetime(2026, 3, 10, 9, 0)


@pytest.fixture
def tags(db):
    db.add_all([Tag(id=str(i), start_time=t) for i, t in enumerate([
        datetime(2026, 3, 8, 23, 0), datetime(2026, 3, 9, 8, 0),
        datetime(2026, 3, 10, 22, 0), datetime(2026, 3, 11, 0, 0)])])
    db.commit()
    return db


def test_tags_filter_by_whole_days_newest_first(tags):
    out = run(routes.list_tags(BEFORE, DAY, db=tags))
    assert [t.id for t in out] == ["2", "1"]


def test_deleting_a_tag(tags):
    assert run(routes.delete_tag("1", db=tags)) == {"message": "Tag deleted"}
    assert tags.get(Tag, "1") is None
    with pytest.raises(HTTPException) as e:
        run(routes.delete_tag("1", db=tags))
    assert e.value.status_code == 404


# --- workouts ------------------------------------------------------------------------

@pytest.fixture
def profile(tmp_path, monkeypatch):
    """ringlink/profile.json for the calorie estimate."""
    monkeypatch.setenv("RINGLINK_DIR", str(tmp_path))

    def write(**p):
        (tmp_path / "profile.json").write_text(json.dumps(p))

    return write


START = datetime(2026, 3, 10, 7, 0)
END = datetime(2026, 3, 10, 7, 20)


def heart_rate(db, *samples):
    db.add_all([HeartRate(timestamp=t, bpm=b, source="workout")
                for t, b in samples])
    db.commit()


def workout(db, **kw):
    kw.setdefault("activity", "cycling")
    kw.setdefault("start_time", START)
    kw.setdefault("end_time", END)
    return run(routes.create_workout(routes.WorkoutCreate(**kw), db=db))


# Keytel et al. 2005 with average HR 120, 60 kg, 50 years, 20 min:
# male   (-55.0969 + 0.6309*120 + 0.1988*60 + 0.2017*50) / 4.184 * 20 = 203.7
# female (-20.4022 + 0.4472*120 - 0.1263*60 + 0.074*50) / 4.184 * 20 = 140.5
@pytest.mark.parametrize("sex, calories", [("male", 204), ("female", 140)])
def test_workout_calories_from_heart_rate(db, profile, sex, calories):
    profile(age=50, weight_kg=60.0, sex=sex)
    heart_rate(db, (START, 100), (datetime(2026, 3, 10, 7, 10), 120),
               (END, 140), (datetime(2026, 3, 10, 7, 21), 200))
    out = workout(db)
    assert out["calories"] == calories and out["hr_samples"] == 3


def test_workout_calories_are_never_negative(db, profile):
    profile(age=20, weight_kg=50.0, sex="male")
    heart_rate(db, (START, 50))
    assert workout(db)["calories"] == 0


# MET * 3.5 * kg / 200 per minute: 9.0 (hard) and 6.0 (the default) at 60 kg
# for 20 min give 189 and 126.
@pytest.mark.parametrize("intensity, calories", [("hard", 189), (None, 126)])
def test_workout_calories_without_heart_rate(db, profile, intensity, calories):
    profile(age=50, weight_kg=60.0)
    out = workout(db, intensity=intensity)
    assert out["calories"] == calories and out["hr_samples"] == 0


def test_workout_is_saved_as_manual_on_its_start_day(db, profile):
    profile()
    out = workout(db, start_time=datetime(2026, 3, 10, 23, 30),
                  end_time=datetime(2026, 3, 11, 0, 30), distance=12000.0,
                  label="night ride", intensity="easy")
    w = db.get(Workout, out["id"])
    assert w.day == DAY and w.source == "manual"
    assert (w.distance, w.label, w.intensity) == (12000.0, "night ride", "easy")


def test_workout_must_end_after_it_starts(db):
    with pytest.raises(HTTPException) as e:
        workout(db, end_time=START)
    assert e.value.status_code == 400


@pytest.fixture
def workouts(db):
    db.add_all([Workout(id=str(i), day=d) for i, d in enumerate([
        date(2026, 3, 8), BEFORE, DAY, date(2026, 3, 11)])])
    db.commit()
    return db


def test_workouts_filter_by_day_newest_first(workouts):
    out = run(routes.list_workouts(BEFORE, DAY, db=workouts))
    assert [w.id for w in out] == ["2", "1"]


def test_deleting_a_workout(workouts):
    assert run(routes.delete_workout("2", db=workouts)) == {
        "message": "Workout deleted"}
    with pytest.raises(HTTPException) as e:
        run(routes.delete_workout("2", db=workouts))
    assert e.value.status_code == 404
