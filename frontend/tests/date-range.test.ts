// lib/date-range.ts turns a widget's date-range setting into the days to
// fetch. "Today" and the selected date are local days, as the user sees
// them, so every expectation is built in local time and must hold in any
// TZ; CI runs this file in UTC, Los Angeles and Auckland.
import { describe, expect, test } from 'vitest';
import { historyStart, isSubDayWindow, resolveDateRange } from '@/lib/date-range';
import type { DateRange } from '@/types';

// A local wall-clock time.
function local(y: number, mo: number, d: number, h = 0, mi = 0): Date {
    return new Date(y, mo - 1, d, h, mi);
}

const NOON = local(2026, 3, 10, 12);

function range(dateRange: DateRange | undefined, now = NOON, date = '2026-03-10', dataKey = 'daily_readiness.score') {
    return resolveDateRange({ dateRange, date, dataKey, now });
}

describe('isSubDayWindow', () => {
    test('only relative windows in hours or minutes with a value', () => {
        expect(isSubDayWindow({ type: 'relative', value: 6, unit: 'hours' })).toBe(true);
        expect(isSubDayWindow({ type: 'relative', value: 30, unit: 'minutes' })).toBe(true);
        expect(isSubDayWindow({ type: 'relative', value: 6, unit: 'days' })).toBe(false);
        expect(isSubDayWindow({ type: 'relative', unit: 'hours' })).toBe(false);
        expect(isSubDayWindow({ type: 'last_30', unit: 'hours' })).toBe(false);
        // value and unit left over from an earlier relative setting
        expect(isSubDayWindow({ type: 'last_30', value: 6, unit: 'hours' })).toBe(false);
        expect(isSubDayWindow(undefined)).toBe(false);
    });
});

describe('resolveDateRange', () => {
    test('intraday keys and tables fetch only the selected day', () => {
        expect(range({ type: 'last_90' }, NOON, '2026-03-10T08:00', 'heartrate.hr_data'))
            .toEqual({ startDate: '2026-03-10', endDate: '2026-03-10' });
        expect(resolveDateRange({ dateRange: { type: 'all' }, date: '2026-03-10', dataKey: 'x', chartType: 'table', now: NOON }))
            .toEqual({ startDate: '2026-03-10', endDate: '2026-03-10' });
        expect(resolveDateRange({ dateRange: { type: 'all' }, date: '2026-03-10T08:00', dataKey: 'x', chartType: 'table', now: NOON }))
            .toEqual({ startDate: '2026-03-10', endDate: '2026-03-10' });
    });

    test('"all" sends no bounds', () => {
        expect(range({ type: 'all' })).toEqual({ startDate: undefined, endDate: undefined });
    });

    test('custom bounds pass through', () => {
        expect(range({ type: 'custom', startDate: '2026-01-01', endDate: '2026-02-01' }))
            .toEqual({ startDate: '2026-01-01', endDate: '2026-02-01' });
    });

    test('relative days, weeks, months and years count back from now', () => {
        expect(range({ type: 'relative', value: 3, unit: 'days' }))
            .toEqual({ startDate: '2026-03-07', endDate: '2026-03-10' });
        expect(range({ type: 'relative', value: 2, unit: 'weeks' }))
            .toEqual({ startDate: '2026-02-24', endDate: '2026-03-10' });
        expect(range({ type: 'relative', value: 1, unit: 'months' }))
            .toEqual({ startDate: '2026-02-08', endDate: '2026-03-10' });
        expect(range({ type: 'relative', value: 1, unit: 'years' }))
            .toEqual({ startDate: '2025-03-10', endDate: '2026-03-10' });
        // a year back over a leap day is a calendar year, not 365 days
        expect(range({ type: 'relative', value: 1, unit: 'years' }, local(2028, 3, 1, 12)))
            .toEqual({ startDate: '2027-03-01', endDate: '2028-03-01' });
        expect(range({ type: 'relative' }))
            .toEqual({ startDate: '2026-03-03', endDate: '2026-03-10' });
    });

    test('a rolling hours window that crosses midnight fetches both days', () => {
        const now = local(2026, 3, 10, 0, 30);
        expect(range({ type: 'relative', value: 2, unit: 'hours' }, now)).toEqual({
            startDate: '2026-03-09',
            endDate: '2026-03-10',
            windowStart: local(2026, 3, 9, 22, 30).toISOString(),
            windowEnd: now.toISOString(),
        });
    });

    test('a minutes window on the selected date ends at that day\'s last millisecond', () => {
        const end = local(2026, 3, 11).getTime() - 1;
        expect(range({ type: 'relative', value: 90, unit: 'minutes', anchor: 'selected_date' }, NOON, '2026-03-10')).toEqual({
            startDate: '2026-03-10',
            endDate: '2026-03-10',
            windowStart: new Date(end - 90 * 60_000).toISOString(),
            windowEnd: new Date(end).toISOString(),
        });
    });

    test('to_today keeps its own start and ends on the local today', () => {
        expect(range({ type: 'to_today', startDate: '2025-11-02' }, NOON, '2026-01-05'))
            .toEqual({ startDate: '2025-11-02', endDate: '2026-03-10' });
    });

    test('selected_day is the selected date only', () => {
        expect(range({ type: 'selected_day' }, NOON, '2026-03-01T10:00'))
            .toEqual({ startDate: '2026-03-01', endDate: '2026-03-01' });
    });

    // Late evening and just after midnight: the UTC date differs from the
    // local one west of UTC in the first case and east of it in the second.
    const LATE = local(2026, 3, 10, 23, 30);
    const EARLY = local(2026, 3, 10, 0, 30);

    test.each([['late evening', LATE], ['just after midnight', EARLY]])('"today" is the local day (%s)', (_, now) => {
        expect(range({ type: 'last_30' }, now)).toEqual({ startDate: '2026-02-08', endDate: '2026-03-10' });
        expect(range({ type: 'last_90' }, now)).toEqual({ startDate: '2025-12-10', endDate: '2026-03-10' });
        expect(range({ type: 'to_today' }, now)).toEqual({ startDate: '2026-02-08', endDate: '2026-03-10' });
        expect(range(undefined, now)).toEqual({ startDate: '2026-03-03', endDate: '2026-03-10' });
        expect(range({ type: 'selected_day' }, now, '')).toEqual({ startDate: '2026-03-10', endDate: '2026-03-10' });
    });

    test('a relative range on the selected date ends on that local day', () => {
        expect(range({ type: 'relative', value: 7, unit: 'days', anchor: 'selected_date' }, NOON, '2026-01-20'))
            .toEqual({ startDate: '2026-01-13', endDate: '2026-01-20' });
    });

    test('a custom range without a start begins 30 local days before the selected date', () => {
        expect(range({ type: 'custom' }, NOON, '2026-01-20'))
            .toEqual({ startDate: '2025-12-21', endDate: '2026-01-20' });
    });
});

describe('historyStart', () => {
    // The expected day is counted on the calendar alone (Date.UTC never
    // sees a zone), so this holds the helper to the same answer in every TZ.
    function calendarDaysBefore(day: string, n: number): string {
        const [y, m, d] = day.split('-').map(Number);
        return new Date(Date.UTC(y, m - 1, d) - n * 86_400_000).toISOString().slice(0, 10);
    }

    test('is 365 calendar days before the selected day, around DST changes too', () => {
        // Days where the old UTC-midnight sum came out one day early:
        // US fall-back week (Los Angeles), April NZ fall-back (Auckland).
        expect(historyStart('2015-11-02')).toBe('2014-11-02');
        expect(historyStart('2015-04-05')).toBe('2014-04-05');
    });

    test('matches the calendar for every day from 2015 to 2034', () => {
        const wrong: string[] = [];
        for (let t = Date.UTC(2015, 0, 1); t < Date.UTC(2035, 0, 1); t += 86_400_000) {
            const day = new Date(t).toISOString().slice(0, 10);
            if (historyStart(day) !== calendarDaysBefore(day, 365)) wrong.push(day);
        }
        expect(wrong).toEqual([]);
    }, 20_000); // 7,300 days: 0.4 to 1 s alone, so Vitest's 5 s default is tight on a busy runner
});
