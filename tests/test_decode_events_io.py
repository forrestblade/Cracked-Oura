"""decode_events file handling: events.jsonl loading, decoded output, the
battery log in the export, and log rotation."""
from __future__ import annotations

import csv
import json
import time

import pytest

import decode_events as de
from conftest import inner_record, time_sync_payload, write_events

T0 = 1_780_000_000 - (1_780_000_000 % 256)
TEMP = bytes([0x16, 0x0D, 0x16, 0x0D])        # 33.50 C
BATT = bytes([0x24, 64]) + (3800).to_bytes(2, "little") + bytes([1])


@pytest.fixture
def export_dir(tmp_path, monkeypatch, ring_analysis_tmp):
    out = tmp_path / "export" / "oura-export"
    monkeypatch.setattr(de, "HERE", tmp_path)
    monkeypatch.setattr(de, "EXPORT_DIR", out)
    monkeypatch.setattr(de, "EXPORT_ZIP", tmp_path / "export" / "oura_export_ring.zip")
    return out


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.reader(f, delimiter=";"))


# --- load_records ------------------------------------------------------------

def test_blank_lines_are_skipped(tmp_path):
    p = tmp_path / "e.jsonl"
    p.write_text("\n" + json.dumps({"ts": T0, "raw": inner_record(0x46, 1, TEMP).hex()})
                 + "\n\n")
    recs = de.load_records(p)
    assert [r["name"] for r in recs] == ["API_TEMP_EVENT"]
    assert recs[0]["lineno"] == 2


def test_unparseable_frame_is_kept_as_unparsed(tmp_path):
    p = write_events(tmp_path / "e.jsonl", [(T0, bytes([0x46, 0x02, 0x00]))])
    (r,) = de.load_records(p)
    assert r["name"] == "UNPARSED" and r["ring_time"] is None
    (d,) = de.decode_all(de.resolve_times([r]))
    assert d["data"] == {"hex": "460200"} and d["utc_ms"] is None


def test_frames_more_than_two_minutes_apart_are_separate_drains(tmp_path):
    """A later drain with a LOWER max ring_time means the ring rebooted."""
    p = write_events(tmp_path / "e.jsonl", [
        (T0, inner_record(0x46, 5000, TEMP)),
        (T0 + 60, inner_record(0x46, 5001, TEMP)),     # same drain
        (T0 + 600, inner_record(0x46, 10, TEMP)),      # new drain, rebooted
    ])
    assert [r["generation"] for r in de.load_records(p)] == [0, 0, 1]


# --- cmd_decode --------------------------------------------------------------

def test_cmd_decode_writes_one_json_line_per_record(tmp_path, capsys):
    raw = inner_record(0x42, 100, time_sync_payload(T0)) + inner_record(0x46, 150, TEMP)
    events = write_events(tmp_path / "e.jsonl", [(T0 + 60, raw)])
    out = tmp_path / "decoded.jsonl"
    de.cmd_decode(events, out)
    lines = [json.loads(x) for x in out.read_text().splitlines()]
    assert [x["type"] for x in lines] == ["0x42", "0x46"]
    assert lines[1]["utc"] == de.iso(T0 * 1000 + 50 * 100)
    assert lines[1]["utc_source"] == "time_sync_0x42"
    assert lines[1]["data"]["temp1_c"] == 33.5
    assert "2 unique records" in capsys.readouterr().out


def test_iso_helpers():
    assert de.iso(None) is None and de.iso_local(None) is None
    assert de.iso(0) == "1970-01-01T00:00:00+00:00"
    assert "+" not in de.iso_local(T0 * 1000)  # local and naive


# --- cmd_export: battery and temperature filters -------------------------------

def test_export_merges_battery_log_and_ring_battery_events(tmp_path, export_dir):
    (tmp_path / "battery_log.jsonl").write_text(
        json.dumps({"ts": T0 - 3600, "level": 90}) + "\n\n")
    raw = (inner_record(0x42, 100, time_sync_payload(T0))
           + inner_record(0x61, 200, BATT))
    de.cmd_export(write_events(tmp_path / "e.jsonl", [(T0 + 60, raw)]), min_temp_c=20)
    batt = read_csv(export_dir / "ringbatterylevel.csv")
    assert batt[0] == ["timestamp", "level", "charging", "in_charger"]
    assert [row[1] for row in batt[1:]] == ["90", "64"]


def test_export_drops_off_finger_temperatures(tmp_path, export_dir):
    cold = bytes([0xD0, 0x07, 0xD0, 0x07])     # 20.00 C
    raw = (inner_record(0x42, 100, time_sync_payload(T0))
           + inner_record(0x46, 110, TEMP) + inner_record(0x46, 120, cold))
    events = write_events(tmp_path / "e.jsonl", [(T0 + 60, raw)])
    de.cmd_export(events, min_temp_c=25)
    temps = read_csv(export_dir / "temperature.csv")[1:]
    assert [float(t[1]) for t in temps] == [92.3]  # 33.5 C in F


def test_export_of_an_empty_capture_writes_headers_only(tmp_path, export_dir):
    events = tmp_path / "e.jsonl"
    events.write_text("")
    de.cmd_export(events, min_temp_c=20)
    for name in ("heartrate.csv", "dailysleep.csv", "dailyactivity.csv"):
        assert len(read_csv(export_dir / name)) == 1
    assert de.EXPORT_ZIP.exists()


# --- rotate_events -----------------------------------------------------------

def test_rotation_waits_for_the_size_limit(tmp_path):
    p = tmp_path / "events.jsonl"
    p.write_text(json.dumps({"ts": 0, "raw": ""}) + "\n")
    de.rotate_events(p)
    assert not (tmp_path / "events.archive.jsonl").exists()
    de.rotate_events(tmp_path / "missing.jsonl")  # no file, no error


def test_rotation_moves_old_lines_and_keeps_recent_and_odd_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(de, "ROTATE_MAX_BYTES", 10)
    p = tmp_path / "events.jsonl"
    old = json.dumps({"ts": time.time() - 10 * 86400, "raw": "aa"}) + "\n"
    new = json.dumps({"ts": time.time(), "raw": "bb"}) + "\n"
    p.write_text(old + "not json\n" + new)
    (tmp_path / "events.archive.jsonl").write_text("earlier\n")
    de.rotate_events(p)
    assert p.read_text() == "not json\n" + new
    assert (tmp_path / "events.archive.jsonl").read_text() == "earlier\n" + old


def test_torn_and_corrupt_lines_are_skipped_with_a_warning(tmp_path, capsys):
    """A drain killed mid-write leaves half a line, and the next drain
    appends onto it. One bad line must not stop every later decode."""
    good = json.dumps({"ts": T0, "raw": inner_record(0x46, 1, TEMP).hex()})
    good2 = json.dumps({"ts": T0 + 1, "raw": inner_record(0x46, 2, TEMP).hex()})
    p = tmp_path / "e.jsonl"
    p.write_text(good + "\n"
                 + '{"ts": 17800, "ra' + good2 + "\n"        # torn + appended
                 + json.dumps({"ts": T0, "raw": "zz"}) + "\n"  # bad hex
                 + json.dumps({"raw": "00"}) + "\n"            # no ts
                 + good2 + "\n")
    recs = de.load_records(p)
    assert [r["ring_time"] for r in recs] == [1, 2]
    assert "skipped 3 unreadable line(s)" in capsys.readouterr().out


def test_torn_battery_log_line_does_not_stop_the_export(tmp_path, export_dir):
    (tmp_path / "battery_log.jsonl").write_text(
        '{"ts": 17' + json.dumps({"ts": T0 - 60, "level": 80}) + "\n"
        + json.dumps({"ts": T0 - 30, "level": 79}) + "\n")
    events = tmp_path / "e.jsonl"
    events.write_text("")
    de.cmd_export(events, min_temp_c=20)
    batt = read_csv(export_dir / "ringbatterylevel.csv")
    assert [row[1] for row in batt[1:]] == ["79"]
