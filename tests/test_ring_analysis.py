"""RMSSD, HR and sleep staging in ringlink/ring_analysis.py."""
from __future__ import annotations

import math
from datetime import datetime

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

    assert vitals["hrv_items"] == [None, 23.2, None]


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


def test_each_staging_condition_decides_on_its_own():
    """Every block misses exactly one condition of deep or REM and must come
    out light. The night above passes with any one condition removed."""
    blocks = [  # (hr, breath_v, motion, state), 6 epochs each
        (70, 1.0, 30, 0),   # awake: moving
        (50, 1.0, 0, 1),    # deep
        (75, 1.0, 0, 1),    # light: classifier asleep and still, HR above median
        (50, 1.0, 10, 1),   # light: classifier asleep, low HR, but moving
        (60, 3.0, 1, 0),    # REM: quiet, irregular breathing
        (60, 0.5, 1, 0),    # light: quiet, regular breathing
    ]
    periods = [period(b * 6 + j, *blk) for b, blk in enumerate(blocks) for j in range(6)]
    night = {"start_ms": START, "end_ms": START + 36 * EPOCH_MS, "periods": periods}
    staging = ra.stage_session(night)

    assert staging["stages_30s"] == (ra.AWAKE * 6 + ra.DEEP * 6 + ra.LIGHT * 12
                                     + ra.REM * 6 + ra.LIGHT * 6)
    # motion 30 / 0 / 0 / 10 / 1 / 1 -> movement 4 / 1 / 1 / 3 / 2 / 2
    assert staging["movement_30s"] == "".join(c * 6 for c in "411322")


def test_epochs_without_a_frame_count_as_medium_movement():
    night = staged_night()
    night["periods"] = [p for p in night["periods"] if not 8 <= (p["utc_ms"] - START) // EPOCH_MS <= 11]

    assert ra.stage_session(night)["movement_30s"][8:12] == "3333"


def test_lowest_heart_rate_and_how_long_before_waking():
    sess = {"start_ms": START, "end_ms": START + 15 * 60_000, "periods": []}
    slow = [1000] * 6  # 60 bpm, in the third 5-minute bucket
    vitals = ra.session_vitals(sess, [ibi_record(START + 7 * 60_000, IBIS),
                                      ibi_record(START + 12 * 60_000, slow)])

    assert vitals["hr_items"] == [None, 74.2, 60.0]
    assert vitals["lowest_heart_rate"] == 60
    assert vitals["average_heart_rate"] == round((74.2 + 60.0) / 2, 1)
    assert vitals["lowest_hr_min_from_end"] == 0  # in the last bucket


def test_ring_hrv_pairs_are_spaced_five_minutes_back_from_the_frame():
    sess = {"start_ms": START, "end_ms": START + 15 * 60_000, "periods": []}
    ring = {"type": 0x5D, "utc_ms": START + 7 * 60_000, "ring_time": None,
            "data": {"samples_5min": [{"hr_bpm": 58, "rmssd_ms": 41},
                                      {"hr_bpm": 52, "rmssd_ms": 30}]}}
    vitals = ra.session_vitals(sess, [ring])

    assert vitals["hrv_items"] == [41.0, 30.0, None]
    assert vitals["hr_items"] == [58.0, 52.0, None]


def test_skin_temperatures_outside_30_to_42_c_are_ignored():
    temps = {"type": 0x75, "utc_ms": START + 1000, "ring_time": None,
             "data": {"temps_c": [36.0, 36.5, 25.0, 45.0]}}

    assert ra.session_vitals(one_bucket_session(), [temps])["temp_c"] == 36.25


def summary_of(stages, grid=None, start_ms=START):
    n = len(stages)
    grid = grid if grid is not None else [None] * n
    staging = {"stages_30s": stages, "movement_30s": "1" * n, "grid": grid}
    sess = {"start_ms": start_ms, "end_ms": start_ms + n * EPOCH_MS, "periods": []}
    return ra.summarize_session(sess, staging, ra.session_vitals(sess, []), {})


def test_latency_waits_for_ten_epochs_in_a_row_asleep():
    stages = ra.AWAKE * 4 + ra.LIGHT * 3 + ra.AWAKE * 3 + ra.LIGHT * 12

    assert summary_of(stages)["latency"] == 10 * 30


def test_restless_periods_count_bursts_not_epochs():
    def g(motion, breath=14.0):
        return {"motion_count": motion, "breath": breath}
    grid = [g(12), g(15), g(11), g(0), g(0), g(20), None, g(0, 2.0), g(0, 40.0), g(0, 16.0)]
    s = summary_of(ra.LIGHT * 10, grid)

    assert s["restless_periods"] == 2
    assert s["average_breath"] == round((14.0 * 6 + 16.0) / 7, 1)  # 2 and 40 dropped


def test_night_belongs_to_the_day_it_ends_and_ids_survive_small_shifts():
    start = int(datetime(2026, 1, 1, 23, 0).timestamp() * 1000)
    s = summary_of(ra.LIGHT * 240, start_ms=start)  # 2 h, ends 01:00

    assert s["day"] == "2026-01-02"
    # A re-decode that moves the start by a few minutes keeps the same id.
    assert summary_of(ra.LIGHT * 240, start_ms=start + 5 * 60_000)["id"] == s["id"]
    assert summary_of(ra.LIGHT * 240, start_ms=start + 60 * 60_000)["id"] != s["id"]


def test_five_minute_stages_are_the_majority_of_ten_epochs():
    stages = ra.AWAKE * 6 + ra.DEEP * 4 + ra.DEEP * 4 + ra.REM * 6

    assert summary_of(stages)["stages_5min"] == ra.AWAKE + ra.REM


def test_sessions_widen_to_the_rings_bedtime_window():
    periods = [period(i, 60, 1.0, 0, 1) for i in range(60)]
    last = periods[-1]["utc_ms"]
    rt = 100_000
    # The 0x76 frame arrives 30 s after the last period and puts bed from
    # 10 min before the first period to 5 min after the last.
    utc = last + 30_000
    bed = {"type": 0x76, "utc_ms": utc, "ring_time": rt,
           "data": {"start_ring_time": rt - (utc - (START - 600_000)) // 100,
                    "end_ring_time": rt - (utc - (last + 300_000)) // 100}}
    (sess,) = ra.detect_sessions(periods + [bed])

    assert (sess["start_ms"], sess["end_ms"]) == (START - 600_000, last + 300_000)


def test_every_sleep_period_frame_of_a_night_is_staged():
    """A 0x6a frame stands for the 30 s epoch that starts at its time, so N
    frames span N epochs. The session used to end at the last frame's
    time, which left N-1 epochs and dropped the last frame of each night."""
    periods = ([period(i, 60, 1.0, 0, 1) for i in range(59)]
               + [period(59, 72, 1.0, 30, 0)])
    (sess,) = ra.detect_sessions(periods)
    staging = ra.stage_session(sess)
    s = ra.summarize_session(sess, staging, ra.session_vitals(sess, []), {})

    assert len(staging["grid"]) == 60
    assert staging["grid"][-1] is periods[-1]["data"]
    assert staging["movement_30s"][-1] == "4"
    assert s["time_in_bed"] == 60 * 30
    assert s["bedtime_end"] == datetime.fromtimestamp(
        (START + 60 * EPOCH_MS) / 1000)


@pytest.mark.parametrize("frames", [59, 60, 61])
def test_five_minute_vitals_line_up_with_the_five_minute_stages(frames):
    """A night of N epochs has ceil(N / 10) five-minute buckets, for the
    stages and for heart rate and HRV alike: no empty bucket after the
    end."""
    periods = [period(i, 60, 1.0, 0, 1) for i in range(frames)]
    (sess,) = ra.detect_sessions(periods)
    staging = ra.stage_session(sess)
    vitals = ra.session_vitals(sess, [ibi_record(START + 1000, IBIS)])
    s = ra.summarize_session(sess, staging, vitals, {})

    assert len(s["stages_5min"]) == -(-frames // 10)
    assert len(vitals["hr_items"]) == len(s["stages_5min"])
    assert len(vitals["hrv_items"]) == len(s["stages_5min"])


def late_night(kind):
    """60 frames (30 min) whose session is not a whole number of 30 s."""
    periods = [period(i, 60, 1.0, 0, 1) for i in range(60)]
    if kind == "late_frame":     # last frame stamped 1 s late
        periods[-1]["utc_ms"] += 1000
        return periods
    last = periods[-1]["utc_ms"]
    rt, utc = 100_000, last + 30_000
    bed = {"type": 0x76, "utc_ms": utc, "ring_time": rt,   # bed ends 14 s later
           "data": {"start_ring_time": rt - (utc - START) // 100,
                    "end_ring_time": rt - (utc - (last + 30_000 + 14_000)) // 100}}
    return periods + [bed]


@pytest.mark.parametrize("kind", ["late_frame", "bedtime_window"])
def test_a_night_not_a_whole_number_of_epochs_gets_no_extra_bucket(kind):
    """Ring times are clamped to receive time and 0x76 windows widen a
    session, so a night can end a few seconds past its last epoch. The
    HR/HRV buckets follow the staged epochs, not the raw milliseconds: a
    sliver bucket after the last stage would hold the night's last IBI
    alone and pull lowest_hr_min_from_end to 0."""
    (sess,) = ra.detect_sessions(late_night(kind))
    assert (sess["end_ms"] - START) % EPOCH_MS != 0
    staging = ra.stage_session(sess)
    slow = [1000] * 6                                   # 60 bpm
    vitals = ra.session_vitals(sess, [
        ibi_record(START + 27 * 60_000, IBIS),          # last 5 min, 74.2
        ibi_record(START + 12 * 60_000, slow),          # third bucket
        ibi_record(sess["end_ms"] - 500, slow),         # past the last epoch
    ])
    s = ra.summarize_session(sess, staging, vitals, {})

    assert len(staging["stages_30s"]) == 60
    assert len(s["stages_5min"]) == 6
    assert len(vitals["hr_items"]) == len(vitals["hrv_items"]) == 6
    assert vitals["hr_items"][2] == 60.0 and vitals["hr_items"][5] == 74.2
    assert vitals["lowest_hr_min_from_end"] == 15


@pytest.mark.parametrize("length_ms", [30 * 60_000, 30 * 60_000 - 10_000])
def test_an_ibi_record_at_the_session_end_is_left_out(length_ms):
    """A session is [start, end). The whole 30-minute night puts end on a
    bucket edge (with <= end that record indexed past the last bucket);
    the night 10 s short rounds up to 60 epochs, so end falls inside the
    last bucket and only the < keeps the record out."""
    sess = {"start_ms": START, "end_ms": START + length_ms, "periods": []}
    slow = [1000] * 6                                   # 60 bpm
    vitals = ra.session_vitals(sess, [ibi_record(START + 27 * 60_000, IBIS),
                                      ibi_record(sess["end_ms"], slow)])

    assert vitals["hr_items"] == [None] * 5 + [74.2]
    assert vitals["lowest_heart_rate"] == 74


def test_detect_sessions_sorts_frames_first():
    long_a = [period(i, 60, 1.0, 0, 1) for i in range(0, 60)]
    long_b = [period(i, 60, 1.0, 0, 1) for i in range(400, 460)]
    sessions = ra.detect_sessions(list(reversed(long_a + long_b)))

    assert [(s["start_ms"] - START) // EPOCH_MS for s in sessions] == [0, 400]


def test_baselines_use_only_the_days_before_inside_the_window():
    b = {"2026-01-01": {"rhr": 1}, "2026-01-10": {"rhr": 10}, "2026-01-14": {"rhr": 14},
         "2026-01-15": {"rhr": 15}, "2026-01-16": {"rhr": 16}, "2026-01-12": {"rhr": None}}

    assert sorted(ra._trailing(b, "2026-01-15", "rhr")) == [1, 10, 14]
    assert sorted(ra._trailing(b, "2026-01-15", "rhr", days=3)) == [14]


# --- scores, activity and the nightly baselines ---------------------------------

PROFILE = {"age": 30, "weight_kg": 80.0, "height_cm": 178, "sex": "male",
           "sleep_need_h": 8.0, "active_cal_target": 500}


def ideal_night(bed_hour, bed_minute):
    tib, total = 9.5 * 3600, 9.25 * 3600
    return {"bedtime_start": datetime(2026, 1, 1, bed_hour, bed_minute),
            "time_in_bed": tib, "total_sleep_duration": total,
            "awake_time": tib - total, "restless_periods": 1, "efficiency": 97,
            "rem_sleep_duration": 0.24 * total, "deep_sleep_duration": 0.21 * total,
            "latency": 600}


def test_sleep_score_of_an_ideal_night_is_100_and_timing_counts():
    score, c = ra.sleep_score(ideal_night(22, 15), PROFILE, {})  # midpoint 03:00
    assert c == dict.fromkeys(c, 100) and score == 100

    late, c_late = ra.sleep_score(ideal_night(4, 15), PROFILE, {})  # midpoint 09:00
    assert c_late["timing"] == 50
    assert late == round((100 * 80 + 50 * 20) / 100)


def test_readiness_temperature_deviation_from_the_trailing_baseline():
    s = {"lowest_heart_rate": None, "average_hrv": None, "temp_c": 36.6,
         "lowest_hr_min_from_end": 0, "total_sleep_duration": 8 * 3600}
    base = {"2026-01-01": {"temp_c": 36.0}, "2026-01-02": {"temp_c": 36.2}}
    _, c, dev = ra.readiness_score(s, PROFILE, base, "2026-01-03")

    assert dev == 0.5
    assert c["body_temperature"] == 80


def test_activity_from_met_minutes():
    end = datetime(2026, 1, 1, 10, 0)
    rec = {"type": 0x50, "utc_ms": int(end.timestamp() * 1000), "ring_time": None,
           "data": {"trailing_hex": bytes([20, 50, 10]).hex()}}  # MET 2.0, 5.0, 1.0
    (day,) = ra.analyze_activity([rec], PROFILE).values()

    assert day["day"] == "2026-01-01"
    assert day["met_items"][598:601] == [2.0, 5.0, 1.0]  # ending at 10:00
    assert day["active_calories"] == int((2.0 + 5.0) * 3.5 * 80 / 200)
    assert (day["low_activity_time"], day["medium_activity_time"], day["resting_time"]) == (60, 60, 60)
    assert day["non_wear_time"] == (1440 - 3) * 60


def test_analyze_scores_long_nights_only_and_saves_baselines(ring_analysis_tmp):
    nap = [period(i, 60, 1.0, 0, 1) for i in range(0, 60)]              # 30 min
    night = [period(i, 60, 1.0, 0, 1) for i in range(1000, 1000 + 420)]  # 3.5 h
    out = ra.analyze(nap + night)

    assert [s["type"] for s in out["sessions"]] == ["sleep", "long_sleep"]
    (scored,) = out["daily_sleep"]
    assert scored["day"] == out["sessions"][1]["day"]
    saved = ra.load_baselines()
    assert list(saved) == [scored["day"]]
    assert saved[scored["day"]]["sleep_score"] == scored["score"]
