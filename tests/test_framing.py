"""openring framing and decoder dispatch: the byte-level parsing every sync
runs on. Synthetic bytes only; no ring or capture needed."""
from __future__ import annotations

import pytest

from openring import decoders, framing
from conftest import inner_record, time_sync_payload


# --- outer frames ------------------------------------------------------------

def test_outer_frames_pack_back_to_back():
    value = bytes([0x0D, 0x02, 0x01, 0x55, 0x13, 0x01, 0x00])
    frames = framing.parse_outer_frames(value)
    assert [f.name for f in frames] == ["battery_resp", "time_sync_resp"]
    assert frames[0].sub_op == 0x01 and frames[0].body == bytes([0x01, 0x55])
    assert frames[0].raw == value[:4]
    assert frames[1].raw == value[4:]


def test_outer_frame_with_empty_body_has_no_sub_op():
    (f,) = framing.parse_outer_frames(bytes([0x29, 0x00]))
    assert f.name == "data_flush_ack"
    assert f.sub_op is None and f.body == b""


def test_outer_parse_stops_at_unknown_opcode_or_truncation():
    assert framing.parse_outer_frames(bytes([0x0D, 0x05, 0x01])) == []
    frames = framing.parse_outer_frames(bytes([0x0D, 0x01, 0x01, 0x99, 0x01, 0x00]))
    assert len(frames) == 1


def test_unknown_opcode_name():
    f = framing.OuterFrame(opcode=0xAB, sub_op=None, body=b"", raw=b"")
    assert f.name == "unknown_ab"


@pytest.mark.parametrize("value, outer", [
    (b"", False),
    (bytes([0x0D, 0x00]), True),
    (bytes([0x46, 0x04, 0, 0, 0, 0]), False),
])
def test_looks_like_outer_frame(value, outer):
    assert framing.looks_like_outer_frame(value) is outer


# --- inner records -----------------------------------------------------------

def test_inner_records_split_and_carry_ring_time():
    value = (inner_record(0x46, 0x0001_0002, bytes([0x16, 0x0D]))
             + inner_record(0x42, 70_000, time_sync_payload(1_780_000_000)))
    recs = framing.parse_inner_records(value)
    assert [r.type_byte for r in recs] == [0x46, 0x42]
    assert recs[0].counter == 0x0002 and recs[0].session == 0x0001
    assert recs[0].ring_time == 0x0001_0002
    assert recs[0].payload == bytes([0x16, 0x0D])
    assert recs[1].ring_time == 70_000


def test_inner_records_stop_on_truncated_tail():
    good = inner_record(0x46, 5, bytes([1, 2]))
    recs = framing.parse_inner_records(good + good[:-1])
    assert len(recs) == 1


def test_inner_record_too_short_for_the_time_header_is_dropped():
    assert framing.parse_inner_records(bytes([0x46, 0x03, 1, 2, 3])) == []


def test_inner_record_with_empty_payload():
    (r,) = framing.parse_inner_records(inner_record(0x41, 9, b""))
    assert r.payload == b"" and r.ring_time == 9


# --- decoder dispatch --------------------------------------------------------

def test_time_sync_decodes_counter():
    d = decoders.decode(0x42, time_sync_payload(1_780_000_000, token=0xFD))
    assert d["token"] == 0xFD
    assert d["ring_unix_time_approx_s"] == 1_780_000_000 // 256 * 256


def test_wrong_length_becomes_a_decode_error_not_an_exception():
    d = decoders.decode(0x42, b"\x00\x01")
    assert "_decode_error" in d and d["hex"] == "0001" and d["len"] == 2


def test_unmapped_type_falls_back_to_hex():
    d = decoders.decode(0xEE, b"\xab")
    assert d["_decoder"] == "raw_hex_fallback"


def test_battery_level_changed_debug_record():
    p = bytes([0x24, 87]) + (3900).to_bytes(2, "little") + bytes([2])
    d = decoders.decode(0x61, p)
    assert d["_dd"] == "DebugDataBatteryLevelChanged"
    assert (d["battery_percentage"], d["battery_voltage_mv"], d["reason"]) == (87, 3900, 2)


@pytest.mark.parametrize("type_byte", sorted(decoders.DECODERS))
def test_no_decoder_raises_on_garbage(type_byte):
    """decode_all runs every record through decode(); one exception there
    would stop the whole sync, so any length of junk must come back as a
    dict."""
    for n in range(0, 40):
        for fill in (0x00, 0x7F, 0xFF):
            assert isinstance(decoders.decode(type_byte, bytes([fill]) * n), dict)


def test_no_debug_data_subtype_raises_on_random_bytes():
    """0x61 dispatches on its first byte; cover every sub-byte."""
    import random
    rng = random.Random(1)
    for sub in range(256):
        for n in range(0, 48, 3):
            p = bytes([sub]) + bytes(rng.randrange(256) for _ in range(n))
            assert isinstance(decoders.decode(0x61, p), dict)


@pytest.mark.parametrize("type_byte, unknown", [
    (0x46, False), (0x33, True), (0x56, True), (0xEE, True),
])
def test_is_structurally_unknown(type_byte, unknown):
    assert decoders.is_structurally_unknown(type_byte) is unknown
