// lib/local-day.ts keeps the dashboard's selected day on today when the
// clock passes local midnight. Every expectation is built in local time;
// CI runs this file in UTC, Los Angeles and Auckland, and the DST tests
// below find that zone's own DST days (UTC has none).
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { format } from 'date-fns';
import { MAX_CHECK_MS, followToday, msUntilNextLocalMidnight, watchLocalDay } from '@/lib/local-day';

function local(y: number, mo: number, d: number, h = 0, mi = 0, s = 0): Date {
    return new Date(y, mo - 1, d, h, mi, s);
}

const DAY_MS = 24 * 60 * 60 * 1000;
const key = (d: Date) => format(d, 'yyyy-MM-dd');

/** Local days of 2026 that are not 24 hours long in this TZ (found
 *  without the code under test, so a broken helper cannot hide them). */
function dstDays(): Date[] {
    const days: Date[] = [];
    for (let d = local(2026, 1, 1); d.getFullYear() === 2026; d = local(2026, d.getMonth() + 1, d.getDate() + 1)) {
        const next = local(2026, d.getMonth() + 1, d.getDate() + 1);
        if (next.getTime() - d.getTime() !== DAY_MS) days.push(d);
    }
    return days;
}

describe('msUntilNextLocalMidnight', () => {
    test('lands on the next local midnight on every day of the year', () => {
        for (let d = local(2026, 1, 1, 13, 37); d.getFullYear() === 2026; d = local(2026, d.getMonth() + 1, d.getDate() + 1, 13, 37)) {
            const at = new Date(d.getTime() + msUntilNextLocalMidnight(d));
            expect(format(at, 'HH:mm:ss.SSS')).toBe('00:00:00.000');
            expect(key(at)).toBe(key(local(2026, d.getMonth() + 1, d.getDate() + 1)));
        }
    });

    test('a DST day is 23 or 25 hours long, not 24', () => {
        const days = dstDays();
        const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
        // UTC has no DST; the US and NZ zones in CI change twice a year.
        expect(days.length).toBe(zone === 'UTC' || zone === 'Etc/UTC' ? 0 : 2);
        for (const d of days) {
            expect([DAY_MS - 3600_000, DAY_MS + 3600_000]).toContain(msUntilNextLocalMidnight(d));
        }
    });
});

describe('followToday', () => {
    test('a user on today moves to the new today', () => {
        const before = local(2026, 3, 10, 9);
        const now = local(2026, 3, 11, 0, 0, 1);
        expect(key(followToday(before, local(2026, 3, 10, 23, 59), now))).toBe('2026-03-11');
    });

    test('a day the user picked stays put', () => {
        const picked = local(2026, 2, 14);
        expect(followToday(picked, local(2026, 3, 10, 23, 59), local(2026, 3, 11))).toBe(picked);
    });
});

describe('watchLocalDay', () => {
    beforeEach(() => vi.useFakeTimers());
    afterEach(() => vi.useRealTimers());

    function watchFrom(start: Date) {
        vi.setSystemTime(start);
        const calls: [string, string][] = [];
        const stop = watchLocalDay((prev, now) => calls.push([key(prev), key(now)]));
        return { calls, stop };
    }

    test('fires once, just after local midnight', () => {
        const { calls, stop } = watchFrom(local(2026, 3, 10, 23, 58));
        vi.advanceTimersByTime(2 * 60_000 - 1000); // 23:59:59
        expect(calls).toEqual([]);
        vi.advanceTimersByTime(1000 + 10);
        expect(calls).toEqual([['2026-03-10', '2026-03-11']]);
        expect(Date.now() - local(2026, 3, 11).getTime()).toBeLessThan(100);
        vi.advanceTimersByTime(60 * 60_000);
        expect(calls.length).toBe(1);
        stop();
    });

    test('keeps going night after night', () => {
        const { calls, stop } = watchFrom(local(2026, 3, 10, 12));
        vi.advanceTimersByTime(3 * DAY_MS);
        expect(calls.map(c => c[1])).toEqual(['2026-03-11', '2026-03-12', '2026-03-13']);
        stop();
    });

    test('rolls at midnight across each DST change in this zone', () => {
        for (const day of dstDays()) {
            const next = local(day.getFullYear(), day.getMonth() + 1, day.getDate() + 1);
            // Start before the 01:00-03:00 switch, so the change falls inside the wait.
            const { calls, stop } = watchFrom(local(day.getFullYear(), day.getMonth() + 1, day.getDate(), 0, 30));
            vi.advanceTimersByTime(next.getTime() - Date.now() - 1000);
            expect(key(new Date())).toBe(key(day));
            expect(calls).toEqual([]);
            vi.advanceTimersByTime(1000 + 10);
            expect(calls).toEqual([[key(day), key(next)]]);
            stop();
        }
    });

    test('catches up within a minute when the clock jumps (sleep, travel)', () => {
        const { calls, stop } = watchFrom(local(2026, 3, 10, 10));
        // The Mac sleeps through the night: wall time jumps, no timer ran.
        vi.setSystemTime(local(2026, 3, 11, 7));
        vi.advanceTimersByTime(MAX_CHECK_MS);
        expect(calls).toEqual([['2026-03-10', '2026-03-11']]);
        stop();
    });

    test('stop() ends the watch', () => {
        const { calls, stop } = watchFrom(local(2026, 3, 10, 23, 59));
        stop();
        vi.advanceTimersByTime(DAY_MS);
        expect(calls).toEqual([]);
    });
});
