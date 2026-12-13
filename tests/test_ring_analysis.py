"""RMSSD, HR and sleep staging in ringlink/ring_analysis.py."""
from __future__ import annotations

import math

import pytest

import ring_analysis as ra

START = 1_780_000_000_000  # ms
EPOCH_MS = ra.EPOCH_S * 1000


def ibi_record(utc_ms, ibis):
    return {"type": 0x60, "utc_ms": utc_ms, "ring_time": None,
            "data": {"ibi_ms": ibis}}


def period(i, hr, breath_v, motion, state, breath=14.0):
    return {"type": 0x6A, "utc_ms": START + i * EPOCH_MS, "ring_time": None,
            "data": {"average_hr": hr, "breath": breath, "breath_v": breath_v,
                     "motion_count": motion, "sleep_state": state}}


def one_bucket_session():
    return {"start_ms": START, "end_ms": START + 299_000, "periods": []}


# --- RMSSD --------------------------------------------------------------------

IBIS = [800, 820, 790, 810, 800, 830]


def reference_rmssd(ibis):
    """Textbook RMSSD: root of the mean of squared successive differences."""
    diffs = [b - a for a, b in zip(ibis, ibis[1:])]
    return math.sqrt(sum(d * d for d in diffs) / len(diffs))


def test_rmssd_matches_the_textbook_formula():
    # Fails if the formula changes (e.g. n-1 denominator, mean absolute
    # difference, SDNN): those give 25.98, 22.0 and 14.7 ms here.
    vitals = ra.session_vitals(one_bucket_session(), [ibi_record(START + 1000, IBIS)])

    assert reference_rmssd(IBIS) == pytest.approx(23.2379, abs=1e-4)
    assert vitals["hrv_items"][0] == round(reference_rmssd(IBIS), 1) == 23.2
    assert vitals["average_hrv"] == 23


def test_heart_rate_is_60000_over_mean_ibi():
    vitals = ra.session_vitals(one_bucket_session(), [ibi_record(START + 1000, IBIS)])

    assert vitals["hr_items"][0] == round(60000 / (sum(IBIS) / len(IBIS)), 1) == 74.2
    assert vitals["lowest_heart_rate"] == 74


def test_rmssd_drops_ectopic_jumps_and_out_of_range_ibis():
    # 250 ms is outside 300..1800 and removed before differencing; the
    # 800 -> 1100 jump (>= 200 ms) is treated as an artefact and skipped.
    noisy = [800, 250, 820, 1100, 810]
    clean_diffs = [20]  # 800->820 only; 820->1100 and 1100->810 are >= 200
    vitals = ra.session_vitals(one_bucket_session(), [ibi_record(START + 1000, noisy)])

    assert vitals["hrv_items"][0] == round(math.sqrt(sum(d * d for d in clean_diffs)), 1)


def test_ring_computed_rmssd_wins_over_ibi_derived():
    ring = {"type": 0x5D, "utc_ms": START + 2000, "ring_time": None,
            "data": {"samples_5min": [{"hr_bpm": 58, "rmssd_ms": 41}]}}
    vitals = ra.session_vitals(one_bucket_session(),
                               [ibi_record(START + 1000, IBIS), ring])

    assert vitals["hrv_items"][0] == 41.0
    assert vitals["hr_items"][0] == 58.0


def test_rmssd_lands_in_its_5_minute_bucket():
    sess = {"start_ms": START, "end_ms": START + 15 * 60_000, "periods": []}
    vitals = ra.session_vitals(sess, [ibi_record(START + 7 * 60_000, IBIS)])

    assert vitals["hrv_items"] == [None, 23.2, None, None]


# --- staging -------------------------------------------------------------------

def staged_night():
    """20 epochs: 6 moving (awake), 8 still + low HR + classifier asleep
    (deep), 6 quiet + irregular breathing + classifier light (REM)."""
    periods = ([period(i, 70, 1.0, 30, 0) for i in range(0, 6)]
               + [period(i, 50, 1.0, 0, 1) for i in range(6, 14)]
               + [period(i, 60, 3.0, 1, 0) for i in range(14, 20)])
    return {"start_ms": START, "end_ms": START + 20 * EPOCH_MS, "periods": periods}


def test_staging_rules_give_awake_deep_rem():
    staging = ra.stage_session(staged_night())

    assert staging["stages_30s"] == (ra.AWAKE * 6 + ra.DEEP * 8 + ra.REM * 6)
    assert staging["movement_30s"] == "4" * 6 + "1" * 8 + "2" * 6


def test_staging_smooths_single_epoch_flicker():
    night = staged_night()
    night["periods"][9] = period(9, 70, 1.0, 30, 0)  # one restless epoch in deep
    staging = ra.stage_session(night)

    assert staging["stages_30s"][9] == ra.DEEP


def test_epochs_without_a_sleep_period_frame_are_awake():
    night = staged_night()
    night["periods"] = [p for p in night["periods"] if not 8 <= (p["utc_ms"] - START) // EPOCH_MS <= 11]
    staging = ra.stage_session(night)

    assert staging["stages_30s"][8:12] == ra.AWAKE * 4


def test_summary_durations_add_up():
    night = staged_night()
    staging = ra.stage_session(night)
    s = ra.summarize_session(night, staging, ra.session_vitals(night, []), {})

    assert s["time_in_bed"] == 20 * 30
    assert s["awake_time"] == 6 * 30
    assert s["deep_sleep_duration"] == 8 * 30
    assert s["rem_sleep_duration"] == 6 * 30
    assert s["light_sleep_duration"] == 0
    assert s["total_sleep_duration"] == 14 * 30
    assert s["efficiency"] == 70
    assert s["latency"] == 6 * 30
    assert s["type"] == "sleep"  # under 3 h asleep counts as a nap


def test_detect_sessions_splits_on_45_minute_gaps_and_drops_blips():
    long_a = [period(i, 60, 1.0, 0, 1) for i in range(0, 60)]          # 30 min
    blip = [period(i, 60, 1.0, 0, 1) for i in range(200, 210)]         # 5 min
    long_b = [period(i, 60, 1.0, 0, 1) for i in range(400, 460)]       # 30 min
    sessions = ra.detect_sessions(long_a + blip + long_b)

    assert [(s["start_ms"] - START) // EPOCH_MS for s in sessions] == [0, 400]
