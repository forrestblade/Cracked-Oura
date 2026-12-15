"""Time resolution in ringlink/decode_events.py (load_records + resolve_times)."""
from __future__ import annotations

import decode_events as de
from conftest import inner_record, time_sync_payload, write_events

T0 = 1_780_000_000 - (1_780_000_000 % 256)  # a 0x42 counter is unix_s // 256
TEMP = bytes([0x16, 0x0D, 0x16, 0x0D])       # 0x46 payload, 33.50 C twice


def resolve(tmp_path, rows):
    return de.resolve_times(de.load_records(write_events(tmp_path / "e.jsonl", rows)))


def by_ring_time(records):
    return {r["ring_time"]: r for r in records}


def test_time_sync_anchor_maps_ring_time_at_100ms_per_tick(tmp_path):
    raw = (inner_record(0x42, 1000, time_sync_payload(T0))
           + inner_record(0x46, 1050, TEMP)
           + inner_record(0x46, 1600, TEMP))
    recs = by_ring_time(resolve(tmp_path, [(T0 + 120, raw)]))

    assert recs[1000]["utc_ms"] == T0 * 1000
    assert recs[1050]["utc_ms"] == T0 * 1000 + 50 * 100
    assert recs[1600]["utc_ms"] == T0 * 1000 + 600 * 100
    assert {r["utc_source"] for r in recs.values()} == {"time_sync_0x42"}


def test_fd_token_switches_to_1ms_ticks(tmp_path):
    raw = (inner_record(0x42, 1000, time_sync_payload(T0, token=0xFD))
           + inner_record(0x46, 6000, TEMP))
    recs = by_ring_time(resolve(tmp_path, [(T0 + 60, raw)]))

    assert recs[6000]["utc_ms"] == T0 * 1000 + 5000


def test_without_anchor_the_newest_record_lands_on_host_time(tmp_path):
    host = 1_780_000_123.0
    raw = inner_record(0x46, 500, TEMP) + inner_record(0x46, 510, TEMP)
    recs = by_ring_time(resolve(tmp_path, [(host, raw)]))

    assert recs[510]["utc_ms"] == int(host * 1000)
    assert recs[500]["utc_ms"] == int(host * 1000) - 10 * 100
    assert recs[500]["utc_source"] == "host_fallback"


def test_stale_ring_clock_anchor_is_rejected(tmp_path):
    # The 0x42 puts the tail two hours before the host received it: the
    # ring clock paused, so the decoder must anchor on the host clock.
    host = T0 + 2 * 3600
    raw = (inner_record(0x42, 1000, time_sync_payload(T0))
           + inner_record(0x46, 1010, TEMP))
    recs = by_ring_time(resolve(tmp_path, [(host, raw)]))

    assert recs[1010]["utc_source"] == "host_corrected(time_sync_0x42)"
    assert recs[1010]["utc_ms"] == host * 1000


def test_no_record_is_placed_after_its_receive_time(tmp_path):
    # Anchor says the tail is 5 min in the future (inside the 15 min
    # tolerance, so the anchor is kept); the causality clamp caps it.
    raw = (inner_record(0x42, 1000, time_sync_payload(T0))
           + inner_record(0x46, 1000 + 3000, TEMP))
    host = T0 + 1
    recs = by_ring_time(resolve(tmp_path, [(host, raw)]))

    assert recs[4000]["utc_source"] == "time_sync_0x42"
    assert recs[4000]["utc_ms"] == host * 1000


def test_reboot_starts_a_new_generation_and_keeps_identical_frames(tmp_path):
    # Drain 1 reaches ring_time 900. Drain 2, ten minutes later, only
    # reaches 520: the ring rebooted. Its first frame is byte-identical to
    # one from boot 1 and must not be deduplicated away.
    boot1 = inner_record(0x46, 500, TEMP) + inner_record(0x46, 900, TEMP)
    boot2 = inner_record(0x46, 500, TEMP) + inner_record(0x46, 520, TEMP)
    h1, h2 = 1_780_000_000.0, 1_780_000_600.0
    recs = resolve(tmp_path, [(h1, boot1), (h2, boot2)])

    assert [(r["generation"], r["ring_time"]) for r in recs] == [
        (0, 500), (0, 900), (1, 500), (1, 520)]
    # Each boot is anchored on its own drain's host time.
    assert recs[1]["utc_ms"] == int(h1 * 1000)
    assert recs[3]["utc_ms"] == int(h2 * 1000)
    assert recs[2]["utc_ms"] == int(h2 * 1000) - 20 * 100


def test_replayed_frames_are_deduplicated(tmp_path):
    raw = inner_record(0x46, 500, TEMP) + inner_record(0x46, 510, TEMP)
    recs = resolve(tmp_path, [(1_780_000_000.0, raw), (1_780_000_010.0, raw)])

    assert [r["ring_time"] for r in recs] == [500, 510]


RING_START = bytes(14)  # 0x41 RingStartInd, fixed 14 bytes


def test_in_stream_ring_start_with_a_lower_ring_time_starts_a_new_segment(tmp_path):
    # One drain: boot 1 reaches 900, then the ring restarts (0x41 at 100).
    # Without the split, boot 2 would be anchored on boot 1's tail and
    # land 78 s before it was received.
    host = 1_780_000_000.0
    raw = (inner_record(0x46, 900, TEMP) + inner_record(0x41, 100, RING_START)
           + inner_record(0x46, 120, TEMP))
    recs = by_ring_time(resolve(tmp_path, [(host, raw)]))

    assert recs[120]["utc_ms"] == int(host * 1000)
    assert recs[100]["utc_ms"] == int(host * 1000) - 20 * 100
    assert recs[900]["utc_ms"] == int(host * 1000)


def test_rtc_beacon_anchors_like_a_time_sync(tmp_path):
    unix_s = 1_780_000_100
    beacon = unix_s.to_bytes(4, "little") + bytes(4) + bytes([0xF6, 0x01])
    raw = inner_record(0x85, 2000, beacon) + inner_record(0x46, 2050, TEMP)
    recs = by_ring_time(resolve(tmp_path, [(unix_s + 60, raw)]))

    assert recs[2050]["utc_source"] == "rtc_beacon_0x85"
    assert recs[2050]["utc_ms"] == unix_s * 1000 + 50 * 100


def test_a_replayed_older_frame_last_in_the_file_does_not_reject_the_anchor(tmp_path):
    # The tail is the record with the highest ring_time, not the last line.
    # A cursor replay appends an old frame (ring_time 1010) after the newest
    # one; taken as the tail, it looked an hour stale and the good 0x42
    # anchor was thrown away.
    host = T0 + 3600
    newest = inner_record(0x42, 1000, time_sync_payload(T0)) + inner_record(0x46, 37000, TEMP)
    replay = inner_record(0x46, 1010, bytes([0x17, 0x0D, 0x17, 0x0D]))
    recs = by_ring_time(resolve(tmp_path, [(host, newest), (host + 10, replay)]))

    assert {r["utc_source"] for r in recs.values()} == {"time_sync_0x42"}
    assert recs[1010]["utc_ms"] == T0 * 1000 + 10 * 100
