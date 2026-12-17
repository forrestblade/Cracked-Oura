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


# --- cmd_export: heart rate sources, charging, local time ----------------------

def ibi_payload(ibis):
    """0x60 IbiAndAmplitudeEvent, inverse of the vendored decoder's IBI bits:
    bits 3-10 in byte i, bit 0 in byte 6+i, bits 1-2 packed in bytes 12-13."""
    p = bytearray(14)
    for i, v in enumerate(ibis):
        p[i] = v >> 3
        p[6 + i] = v & 1
        mid = (v >> 1) & 3
        if i < 4:
            p[12] |= mid << (6 - 2 * i)
        else:
            p[13] |= mid << (6 - 2 * (i - 4))
    return bytes(p)


def green_payload(samples):
    """0x80 GreenIbiQuality: (value_11bit, quality_a, quality_b) per pair."""
    out = bytearray()
    for v, qa, qb in samples:
        out += bytes([v >> 3, (v & 7) | (qa << 3) | (qb << 5)])
    return bytes(out)


def test_ibi_payload_round_trips_through_the_decoder():
    from openring import decoders
    ibis = [800, 801, 1023, 1500, 333, 2047]
    assert decoders.decode(0x60, ibi_payload(ibis))["ibi_ms"] == ibis


def test_export_heart_rate_from_hrv_pairs_ibis_and_green_led(tmp_path, export_dir):
    raw = (inner_record(0x42, 100, time_sync_payload(T0))
           # two (hr, rmssd) pairs: the last at the frame, the first 5 min before
           + inner_record(0x5D, 100 + 6000, bytes([55, 40, 57, 42]))
           # six IBIs of 1000 ms -> 60 bpm; 100 ms is out of range and dropped
           + inner_record(0x60, 100 + 9000, ibi_payload([1000, 1000, 1000, 1000, 1000, 100]))
           # green LED: three good 750 ms samples -> 80 bpm, one bad-quality one
           + inner_record(0x80, 100 + 12000, green_payload(
               [(750, 0, 0), (750, 1, 0), (750, 0, 0), (400, 2, 0)])))
    de.cmd_export(write_events(tmp_path / "e.jsonl", [(T0 + 1260, raw)]), min_temp_c=20)
    hr = read_csv(export_dir / "heartrate.csv")[1:]
    t = T0 * 1000

    assert hr == [
        [de.iso_local(t + 300_000), "55", "rest"],
        [de.iso_local(t + 600_000), "57", "rest"],
        [de.iso_local(t + 900_000), "60", "awake"],
        [de.iso_local(t + 1_200_000), "80", "awake"],
    ]


def test_export_marks_battery_rows_while_charging(tmp_path, export_dir):
    raw = (inner_record(0x42, 100, time_sync_payload(T0))
           + inner_record(0x45, 150, bytes([8]))       # state 8: charging
           + inner_record(0x61, 200, BATT))
    de.cmd_export(write_events(tmp_path / "e.jsonl", [(T0 + 60, raw)]), min_temp_c=20)

    assert read_csv(export_dir / "ringbatterylevel.csv")[1:] == [
        [de.iso_local(T0 * 1000 + 100 * 100), "64", "1", "1"]]


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
def test_iso_local_is_wall_clock_time_not_utc(monkeypatch):
    monkeypatch.setenv("TZ", "America/Chicago")
    time.tzset()
    try:
        # 2026-01-01T12:00:00Z is 06:00 in Chicago (CST, UTC-6).
        assert de.iso_local(1_767_268_800_000) == "2026-01-01T06:00:00"
    finally:
        monkeypatch.undo()
        time.tzset()
