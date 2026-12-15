// A trend widget's "last N days" range is anchored on today. The widget
// learns the local day from watchLocalDay and hands resolveDateRange the
// "now" that rangeNow builds from it, so the range moves at local midnight
// whether the user is on today or sits on a day they picked. Expectations
// are local days; CI runs this file in UTC, Los Angeles and Auckland, and
// the DST test finds that zone's own DST days.
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { format } from 'date-fns';
import { rangeNow, resolveDateRange } from '@/lib/date-range';
import { followToday, watchLocalDay } from '@/lib/local-day';
import type { DateRange } from '@/types';

function local(y: number, mo: number, d: number, h = 0, mi = 0, s = 0): Date {
    return new Date(y, mo - 1, d, h, mi, s);
}

const DAY_MS = 24 * 60 * 60 * 1000;
const key = (d: Date) => format(d, 'yyyy-MM-dd');

/** Local days of 2026 that are not 24 hours long here (built without the
 *  code under test). */
function dstDays(): Date[] {
    const days: Date[] = [];
    for (let d = local(2026, 1, 1); d.getFullYear() === 2026; d = local(2026, d.getMonth() + 1, d.getDate() + 1)) {
        const next = local(2026, d.getMonth() + 1, d.getDate() + 1);
        if (next.getTime() - d.getTime() !== DAY_MS) days.push(d);
    }
    return days;
}

// Ranges whose end is today, and what they fetch, as local days.
const TODAY_ANCHORED: [string, DateRange | undefined, number][] = [
    ['default (no setting)', undefined, 7],
    ['last_30', { type: 'last_30' }, 30],
    ['last_90', { type: 'last_90' }, 90],
    ['relative 14 days', { type: 'relative', value: 14, unit: 'days' }, 14],
    ['relative 2 weeks', { type: 'relative', value: 2, unit: 'weeks' }, 14],
    ['to_today', { type: 'to_today' }, 30],
];

const DAY_RANGES: (DateRange | undefined)[] = [
    ...TODAY_ANCHORED.map(r => r[1]),
    { type: 'relative', value: 3, unit: 'months' },
    { type: 'relative', value: 1, unit: 'years' },
    { type: 'relative' },
    { type: 'relative', value: 5, unit: 'days', anchor: 'selected_date' },
    { type: 'selected_day' },
    { type: 'custom', startDate: '2026-01-01', endDate: '2026-02-01' },
    { type: 'all' },
];

describe('rangeNow', () => {
    test('a whole-day range gets the start of the local day, whatever the time', () => {
        const at = rangeNow({ type: 'last_30' }, local(2026, 3, 10, 0, 0, 5).getTime(), '2026-03-11');
        expect(at.getTime()).toBe(local(2026, 3, 11).getTime());
    });

    test('a sub-day window keeps the exact time', () => {
        const ms = local(2026, 3, 10, 13, 37).getTime();
        expect(rangeNow({ type: 'relative', value: 6, unit: 'hours' }, ms, '2026-03-10').getTime()).toBe(ms);
    });

    test('for whole-day ranges the result is the same as with the real time, all year', () => {
        // Every day of 2026 (DST days included) at several times of day.
        // About 28,000 cases: collect the mismatches and assert once (an
        // expect() per case took 6.6 s on a busy machine).
        const mismatches: string[] = [];
        // resolveDateRange is pure, so a "now" it has already seen for this
        // range gives the same answer again. rangeNow is still called for
        // every case and its result looked up by exact time: when it is right
        // all hours of a day share one entry, which halves the work.
        const seen = DAY_RANGES.map(() => new Map<number, string>());
        for (let d = local(2026, 1, 1); d.getFullYear() === 2026; d = local(2026, d.getMonth() + 1, d.getDate() + 1)) {
            for (const h of [0, 1, 2, 3, 12, 23]) {
                const real = local(2026, d.getMonth() + 1, d.getDate(), h, 30);
                DAY_RANGES.forEach((dateRange, r) => {
                    const input = { dateRange, date: '2026-02-14', dataKey: 'daily_readiness.score' };
                    const now = rangeNow(dateRange, real.getTime(), key(real));
                    let got = seen[r].get(now.getTime());
                    if (got === undefined) {
                        got = JSON.stringify(resolveDateRange({ ...input, now }));
                        seen[r].set(now.getTime(), got);
                    }
                    const want = JSON.stringify(resolveDateRange({ ...input, now: real }));
                    if (got !== want) {
                        mismatches.push(`${real.toString()} ${JSON.stringify(dateRange)}: ${got} != ${want}`);
                    }
                });
            }
        }
        expect(mismatches).toEqual([]);
    }, 20_000); // about 2 s alone; Vitest's 5 s default is too tight on a busy runner
});

describe('trend ranges at local midnight', () => {
    beforeEach(() => vi.useFakeTimers());
    afterEach(() => vi.useRealTimers());

    /** The widget's inputs as SmartTrendWidgetCanvas keeps them: the
     *  dashboard's selected day (followToday), the local day from
     *  watchLocalDay, and nowTick, which for whole-day ranges is set once at
     *  mount and never moves. */
    function mountAt(start: Date, selected: Date) {
        vi.setSystemTime(start);
        const nowTick = Date.now();
        const state = { selected, today: key(start) };
        const stop = watchLocalDay((previousToday, now) => {
            state.selected = followToday(state.selected, previousToday, now);
            state.today = key(now);
        });
        const range = (dateRange: DateRange | undefined) => resolveDateRange({
            dateRange,
            date: key(state.selected),
            dataKey: 'daily_readiness.score',
            now: rangeNow(dateRange, nowTick, state.today),
        });
        return { state, range, stop };
    }

    const expected = (today: Date, days: number) => ({
        startDate: key(local(today.getFullYear(), today.getMonth() + 1, today.getDate() - days)),
        endDate: key(today),
    });

    for (const [who, selectedOf] of [
        ['a user on today', (start: Date) => start],
        ['a user on a picked day', () => local(2026, 2, 14)],
    ] as const) {
        test(`${who}: today-anchored ranges move to the new day`, () => {
            const start = local(2026, 3, 10, 23, 58);
            const { range, stop } = mountAt(start, selectedOf(start));
            for (const [, dr, days] of TODAY_ANCHORED) {
                expect(range(dr).endDate).toBe('2026-03-10');
                if (dr?.type !== 'to_today') expect(range(dr)).toEqual(expected(local(2026, 3, 10), days));
            }
            vi.advanceTimersByTime(2 * 60_000 + 10);
            for (const [, dr, days] of TODAY_ANCHORED) {
                expect(range(dr).endDate).toBe('2026-03-11');
                if (dr?.type !== 'to_today') expect(range(dr)).toEqual(expected(local(2026, 3, 11), days));
            }
            stop();
        });
    }

    test('ranges tied to a picked day stay on it', () => {
        const { range, stop } = mountAt(local(2026, 3, 10, 23, 58), local(2026, 2, 14));
        const anchored: DateRange = { type: 'relative', value: 5, unit: 'days', anchor: 'selected_date' };
        vi.advanceTimersByTime(2 * 60_000 + 10);
        expect(range(anchored)).toEqual({ startDate: '2026-02-09', endDate: '2026-02-14' });
        expect(range({ type: 'selected_day' })).toEqual({ startDate: '2026-02-14', endDate: '2026-02-14' });
        stop();
    });

    test('moves at midnight after each DST change in this zone, on today and on a picked day', () => {
        for (const day of dstDays()) {
            const next = local(day.getFullYear(), day.getMonth() + 1, day.getDate() + 1);
            for (const selected of [day, local(2026, 2, 14)]) {
                // Mount before the 01:00-03:00 switch so it falls inside the wait.
                const { range, stop } = mountAt(local(day.getFullYear(), day.getMonth() + 1, day.getDate(), 0, 30), selected);
                vi.advanceTimersByTime(next.getTime() - Date.now() - 1000);
                expect(range({ type: 'last_30' })).toEqual(expected(day, 30));
                vi.advanceTimersByTime(1000 + 10);
                expect(range({ type: 'last_30' })).toEqual(expected(next, 30));
                expect(range({ type: 'relative', value: 7, unit: 'days' })).toEqual(expected(next, 7));
                stop();
            }
        }
    });
});
