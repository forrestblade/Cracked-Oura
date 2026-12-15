// isIntradayKey decides whether a widget's field is a day of samples (the
// date range is then locked to the selected day) or one value per day. The
// field names are the columns in backend/src/models.py.
import { describe, expect, test } from 'vitest';
import { isIntradayKey } from '@/lib/utils';

describe('isIntradayKey', () => {
    test.each([
        'sleep_session.hr_data',
        'sleep_session.hrv_data',
        'sleep_session.movement_30_sec',
        'sleep_session.sleep_phase_5_min',
        'sleep_session.sleep_phase_30_sec',
        'activity.class_5_min',
        'activity.met',
        'activity.met.items',
        'activity.stress',
        'Sleep_Session.HR_DATA',
        'sleep.hypnogram',
    ])('%s is intraday', (key) => {
        expect(isIntradayKey(key)).toBe(true);
    });

    test.each([
        // one number a day whose name only contains an intraday word
        'activity.average_met',
        'activity.high_activity_met_minutes',
        'activity.medium_activity_met_minutes',
        'activity.low_activity_met_minutes',
        'activity.sedentary_met_minutes',
        'activity.target_meters',
        'activity.meters_to_target',
        'readiness.stress_high',
        'resilience.stress',
        'sleep_session.average_hrv',
        'sleep_session.average_heart_rate',
        'sleep.score',
        'activity.contributors.meet_daily_targets',
        '',
    ])('%s is daily', (key) => {
        expect(isIntradayKey(key)).toBe(false);
    });
});
