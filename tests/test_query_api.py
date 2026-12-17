"""backend/src/api/routes.py query_data: /api/query picks the date column
(day or timestamp) per model and applies the date filters to it."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.src.api import routes
from backend.src.models import Base, HeartRate, RingConfiguration, Sleep, Tag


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



@pytest.mark.parametrize("path", ["sleep.recommendation.x", "sleep.score.x"])
def test_json_key_on_a_plain_column_is_a_bad_request(db, path):
    # The widget editor accepts typed paths; a key under a column that holds
    # no JSON is the caller's mistake (it was a 500 for text columns).
    with pytest.raises(HTTPException) as e:
        routes.query_data(path, None, None, db=db)
    assert e.value.status_code == 400

# --- domains without a `day` column ------------------------------------------

@pytest.fixture
def db_meta():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add_all([
        Tag(id="t1", start_time=datetime(2026, 1, 1, 21, 0),
            end_time=datetime(2026, 1, 1, 22, 0),
            tag_type_code="tag_generic_caffeine", comment="espresso"),
        Tag(id="t2", start_time=datetime(2026, 1, 3, 8, 0),
            tag_type_code="tag_generic_alcohol"),
        RingConfiguration(id="r1", firmware_version="2.9.30", size=10,
                          color="silver", hardware_type="gen4"),
    ])
    session.commit()
    yield session
    session.close()


def test_tag_uses_start_time(db_meta):
    out = routes.query_data("tag.tag_type_code", None, None, db=db_meta)
    assert out == [
        {"date": "2026-01-01T21:00:00", "value": "tag_generic_caffeine"},
        {"date": "2026-01-03T08:00:00", "value": "tag_generic_alcohol"},
    ]


def test_tag_filtered_by_whole_days(db_meta):
    out = routes.query_data("tag.comment", date(2026, 1, 1),
                            date(2026, 1, 1), db=db_meta)
    assert out == [{"date": "2026-01-01T21:00:00", "value": "espresso"}]


def test_ring_configuration_has_no_date(db_meta):
    # The ring's configuration is a current state, not a series: one row per
    # ring with no date, and date filters do not drop it.
    out = routes.query_data("ring_configuration.firmware_version",
                            date(2026, 1, 1), date(2026, 1, 2), db=db_meta)
    assert out == [{"date": None, "value": "2.9.30"}]


# --- every path the dashboard field picker offers ----------------------------

# Copy of JSON_HINTS in frontend/src/components/dashboard/DataFieldSelector.tsx:
# a JSON column listed here is offered as its keys, any other column as itself.
PICKER_JSON_HINTS = {
    "sleep": {"contributors": [
        "deep_sleep", "efficiency", "latency", "rem_sleep", "restfulness",
        "timing", "total_sleep"]},
    "readiness": {"contributors": [
        "activity_balance", "body_temperature", "hrv_balance",
        "previous_day_activity", "previous_night", "recovery_index",
        "resting_heart_rate", "sleep_balance"]},
    "activity": {"contributors": [
        "meet_daily_targets", "move_every_hour", "recovery_time",
        "stay_active", "training_frequency", "training_volume"]},
}


def picker_paths():
    """The paths DataFieldSelector builds from /api/schema."""
    out = []
    for domain, fields in routes.get_schema().items():
        for f in fields:
            keys = PICKER_JSON_HINTS.get(domain, {}).get(f["name"])
            if f["is_json"] and keys:
                out += [f"{domain}.{f['name']}.{k}" for k in keys]
            else:
                out.append(f"{domain}.{f['name']}")
    return out


def test_picker_hints_match_the_frontend():
    src = (Path(__file__).resolve().parents[1] / "frontend" / "src"
           / "components" / "dashboard" / "DataFieldSelector.tsx").read_text()
    for keys in (k for d in PICKER_JSON_HINTS.values() for k in d.values()):
        assert "fields: [" + ", ".join(f"'{k}'" for k in keys) + "]" in src


@pytest.fixture
def client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool

    from backend.src.database import get_db

    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    when = datetime(2026, 1, 1, 22, 0)
    day = date(2026, 1, 1)
    # One full row per table: every column gets a value of its type.
    for model in Base.__subclasses__():
        row = model()
        for col in model.__table__.columns:
            py = col.type.python_type
            if col.name == "day":
                val = day
            elif py is datetime:
                val = when
            elif py is date:
                val = day
            elif py is bool:
                val = True
            elif py in (int, float):
                val = py(1)
            elif col.name == "type":
                val = "long_sleep"  # sleep_session keeps only main sleeps
            elif py is str:
                val = "x"
            else:  # JSON
                val = {"deep_sleep": 1, "activity_balance": 1,
                       "meet_daily_targets": 1, "items": [1, 2],
                       "interval": 300}
            setattr(row, col.name, val)
        session.add(row)
    session.commit()

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db] = lambda: session
    yield TestClient(app)
    session.close()


@pytest.mark.parametrize("dates", [{}, {"start_date": "2026-01-01",
                                        "end_date": "2026-01-01"}])
def test_every_picker_path_is_served(client, dates):
    failed = {}
    for path in picker_paths():
        r = client.get("/api/query", params={"path": path, **dates})
        if r.status_code != 200 or len(r.json()) != 1:
            failed[path] = (r.status_code, r.text[:120])
    assert not failed, "\n".join(f"{p}: {r}" for p, r in failed.items())
