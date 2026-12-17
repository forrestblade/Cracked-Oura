// lib/data-processing.ts turns /api/query rows into chart points: daily rows
// get every missing day filled with null, intraday samples are laid on an
// even time grid, and long daily ranges are averaged per week/month/year.
// Dates without a zone are local time, as the app reads them, so the
// expectations below are built in local time too and hold in any TZ.
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
    aggregateDailySeries,
    normalizeTimeSeriesData,
    pickAutoAggregationInterval,
    type DatedRow,
} from '@/lib/data-processing';
import type { TimeSeriesPoint } from '@/types/data';

const MIN = 60_000;

// ISO string (UTC) of a local wall-clock time, the way the grid labels points.
function localIso(y: number, mo: number, d: number, h = 0, mi = 0): string {
    return new Date(y, mo - 1, d, h, mi).toISOString();
}

function daily(date: string, value: number | null): TimeSeriesPoint {
    return { date, value, score: value };
}

afterEach(() => {
    vi.restoreAllMocks();
});

describe('pickAutoAggregationInterval', () => {
    const span = (from: string, to: string) => [daily(from, 1), daily(to, 1)];

    test('no data, no interval', () => {
        expect(pickAutoAggregationInterval([])).toBeNull();
    });

    test('picks by the span between the first and last point', () => {
        expect(pickAutoAggregationInterval(span('2024-01-01', '2024-04-29'))).toBeNull(); // 119 days
        expect(pickAutoAggregationInterval(span('2024-01-01', '2024-04-30'))).toBe('week'); // 120 days
        expect(pickAutoAggregationInterval(span('2023-01-01', '2024-01-01'))).toBe('month'); // 365 days
        expect(pickAutoAggregationInterval(span('2019-01-01', '2023-12-31'))).toBe('year'); // 1825 days
    });

    test('an unreadable date gives no interval instead of a guess', () => {
        expect(pickAutoAggregationInterval(span('garbage', '2024-01-01'))).toBeNull();
        expect(pickAutoAggregationInterval(span('2020-01-01', ''))).toBeNull();
    });
});

describe('aggregateDailySeries', () => {
    test('empty data or no keys returns the input untouched', () => {
        const data = [daily('2024-01-01', 1)];
        expect(aggregateDailySeries([], ['score'], 'week')).toEqual([]);
        expect(aggregateDailySeries(data, [], 'week')).toBe(data);
    });

    test('weeks start on Monday and are averaged by default', () => {
        const data = [
            daily('2024-01-01', 10), // Monday
            daily('2024-01-07', 20), // Sunday, same week
            daily('2024-01-08', 30), // next Monday
        ];
        expect(aggregateDailySeries(data, ['score'], 'week')).toEqual([
            { date: '2024-01-01', value: 15, score: 15 },
            { date: '2024-01-08', value: 30, score: 30 },
        ]);
    });

    test('month and year buckets with sum and median', () => {
        const data = [
            daily('2024-01-05', 1),
            daily('2024-01-20', 3),
            daily('2024-01-31', 8),
            daily('2024-02-01', 4),
            daily('2024-02-02', 6),
            daily('2025-03-01', 100),
        ];
        expect(aggregateDailySeries(data, ['score'], 'month', 'sum').map(p => [p.date, p.score])).toEqual([
            ['2024-01-01', 12],
            ['2024-02-01', 10],
            ['2025-03-01', 100],
        ]);
        expect(aggregateDailySeries(data, ['score'], 'month', 'median').map(p => p.score)).toEqual([3, 5, 100]);
        expect(aggregateDailySeries(data, ['score'], 'year', 'median').map(p => [p.date, p.score])).toEqual([
            ['2024-01-01', 4],
            ['2025-01-01', 100],
        ]);
    });

    test('"last" takes the latest day, not the last row given', () => {
        const data = [daily('2024-01-20', 3), daily('2024-01-31', 8), daily('2024-01-05', 1)];
        expect(aggregateDailySeries(data, ['score'], 'month', 'last')[0].score).toBe(8);
    });

    test('buckets come out in date order whatever the input order', () => {
        const data = [daily('2024-03-10', 3), daily('2024-01-10', 1), daily('2024-02-10', 2)];
        expect(aggregateDailySeries(data, ['score'], 'month').map(p => p.date))
            .toEqual(['2024-01-01', '2024-02-01', '2024-03-01']);
    });

    test('numeric strings count; null, text, NaN, Infinity and objects do not', () => {
        const data: TimeSeriesPoint[] = [
            { date: '2024-01-01', value: null, score: '10' },
            { date: '2024-01-02', value: null, score: null },
            { date: '2024-01-03', value: null, score: 'n/a' },
            { date: '2024-01-04', value: null, score: '' },
            { date: '2024-01-05', value: null, score: Number.NaN },
            { date: '2024-01-06', value: null, score: Number.POSITIVE_INFINITY },
            { date: '2024-01-07', value: null, score: { avg: 5 } },
            { date: '2024-01-07', value: null, score: 20 },
        ];
        expect(aggregateDailySeries(data, ['score'], 'week')).toEqual([
            { date: '2024-01-01', value: 15, score: 15 },
        ]);
    });

    test('rows with unreadable dates are skipped', () => {
        const data = [daily('not a date', 99), daily('', 99), daily('2024-01-02', 4)];
        expect(aggregateDailySeries(data, ['score'], 'week')).toEqual([
            { date: '2024-01-01', value: 4, score: 4 },
        ]);
    });

    test('a bucket with no usable value at all is left out', () => {
        const data = [daily('2024-01-01', null), daily('2024-01-15', 2)];
        expect(aggregateDailySeries(data, ['score'], 'week').map(p => p.date)).toEqual(['2024-01-15']);
    });

    test('several keys: the first is also `value`, a missing one is null', () => {
        const data: TimeSeriesPoint[] = [
            { date: '2024-01-01', value: null, a: 1, b: 10 },
            { date: '2024-01-02', value: null, a: 3 },
            { date: '2024-02-01', value: null, a: 5 },
        ];
        expect(aggregateDailySeries(data, ['a', 'b'], 'month')).toEqual([
            { date: '2024-01-01', value: 2, a: 2, b: 10 },
            { date: '2024-02-01', value: 5, a: 5, b: null },
        ]);
    });

    test('the first key falls back to `value` when the row lacks it', () => {
        const data: TimeSeriesPoint[] = [
            { date: '2024-01-01', value: 4 },
            { date: '2024-01-02', value: 6 },
        ];
        expect(aggregateDailySeries(data, ['score', 'other'], 'week')).toEqual([
            { date: '2024-01-01', value: 5, score: 5, other: null },
        ]);
    });
});

describe('normalizeTimeSeriesData: daily rows', () => {
    const row = (date: string, score: unknown): DatedRow => ({ date, score });

    test('nothing to show without data or a range', () => {
        expect(normalizeTimeSeriesData([], 'score')).toEqual({ data: [], isIntraday: false });
        expect(normalizeTimeSeriesData([], 'score', null, '2024-01-01')).toEqual({ data: [], isIntraday: false });
    });

    test('a range with no data gives one null per day, both ends included', () => {
        expect(normalizeTimeSeriesData([], 'score', null, '2024-02-28', '2024-03-01')).toEqual({
            data: [
                { date: '2024-02-28', value: null, score: null },
                { date: '2024-02-29', value: null, score: null },
                { date: '2024-03-01', value: null, score: null },
            ],
            isIntraday: false,
        });
    });

    test('missing days are filled with null and rows pass through as given', () => {
        const first = row('2024-01-01', 80);
        const third = row('2024-01-03', 82);
        const out = normalizeTimeSeriesData([third, first], 'score');
        expect(out.isIntraday).toBe(false);
        expect(out.data).toEqual([first, { date: '2024-01-02', value: null, score: null }, third]);
        expect(out.data[0]).toBe(first);
    });

    test('the requested range trims and pads the data', () => {
        const data = [row('2024-01-01', 1), row('2024-01-02', 2), row('2024-01-03', 3)];
        expect(normalizeTimeSeriesData(data, 'score', null, '2024-01-02', '2024-01-04').data).toEqual([
            row('2024-01-02', 2),
            row('2024-01-03', 3),
            { date: '2024-01-04', value: null, score: null },
        ]);
    });

    test('a time on the requested range is ignored for daily rows', () => {
        const data = [row('2024-01-01', 1), row('2024-01-02', 2)];
        expect(normalizeTimeSeriesData(data, 'score', null, '2024-01-02T13:00:00', '2024-01-02T23:00:00').data)
            .toEqual([row('2024-01-02', 2)]);
    });

    test('a duplicate day keeps the first row', () => {
        const a = row('2024-01-01', 1);
        const b = row('2024-01-01', 2);
        expect(normalizeTimeSeriesData([a, b, row('2024-01-02', 3)], 'score').data).toEqual([a, row('2024-01-02', 3)]);
    });

    test('a JSON string that is not a list stays a daily value', () => {
        const data = [row('2024-01-01', '{"deep": 3}'), row('2024-01-02', 'not json')];
        const out = normalizeTimeSeriesData(data, 'score');
        expect(out.isIntraday).toBe(false);
        expect(out.data).toHaveLength(2);
    });

    test('a range that ends before it starts gives no points', () => {
        expect(normalizeTimeSeriesData([], 'score', null, '2024-01-05', '2024-01-01').data).toEqual([]);
    });
});

describe('normalizeTimeSeriesData: intraday samples', () => {
    test('nested samples land on a 5-minute grid with nulls in the gaps', () => {
        const items = [
            { timestamp: '2024-01-01T10:00:00', bpm: 60 },
            { timestamp: '2024-01-01T10:06:00', bpm: 62 }, // 1 min off the 10:05 slot
            { timestamp: '2024-01-01T10:20:00', bpm: 70 },
        ];
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', hr: items }], 'hr');
        expect(out).toEqual({
            data: [
                { date: localIso(2024, 1, 1, 10, 0), value: 60, hr: 60 },
                { date: localIso(2024, 1, 1, 10, 5), value: 62, hr: 62 },
                { date: localIso(2024, 1, 1, 10, 10), value: null, hr: null },
                { date: localIso(2024, 1, 1, 10, 15), value: null, hr: null },
                { date: localIso(2024, 1, 1, 10, 20), value: 70, hr: 70 },
            ],
            isIntraday: true,
            currentDay: '2024-01-01',
            currentIndex: 0,
            totalDays: 1,
        });
    });

    test('samples stored as a JSON string or under `items` are read the same', () => {
        const items = [
            { timestamp: '2024-01-01T10:05:00', score: 1 },
            { timestamp: '2024-01-01T10:00:00', score: 2 },
        ];
        const fromString = normalizeTimeSeriesData([{ date: '2024-01-01', x: JSON.stringify(items) }], 'x');
        const fromItems = normalizeTimeSeriesData([{ date: '2024-01-01', x: { items } }], 'x');
        expect(fromString.data.map(p => p.x)).toEqual([2, 1]);
        expect(fromItems.data).toEqual(fromString.data);
    });

    test('the value is read from bpm, score, value or average, in that order', () => {
        const items = [
            { timestamp: '2024-01-01T10:00:00', bpm: null, score: 5 },
            { timestamp: '2024-01-01T10:05:00', value: 6, average: 7 },
            { timestamp: '2024-01-01T10:10:00', average: 8 },
            { timestamp: '2024-01-01T10:15:00' },
        ];
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', x: items }], 'x');
        expect(out.data.map(p => p.value)).toEqual([5, 6, 8, null]);
    });

    test('the selected day is clamped to the rows there are', () => {
        const day = (date: string, bpm: number): DatedRow =>
            ({ date, hr: [{ timestamp: `${date}T08:00:00`, bpm }] });
        const data = [day('2024-01-01', 50), day('2024-01-02', 51), day('2024-01-03', 52)];
        expect(normalizeTimeSeriesData(data, 'hr').currentDay).toBe('2024-01-03');
        expect(normalizeTimeSeriesData(data, 'hr', 0).data[0].hr).toBe(50);
        expect(normalizeTimeSeriesData(data, 'hr', 99).currentIndex).toBe(2);
        expect(normalizeTimeSeriesData(data, 'hr', -4).currentIndex).toBe(0);
    });

    test('samples with unreadable timestamps are dropped', () => {
        const items = [
            { timestamp: 'garbage', bpm: 1 },
            { timestamp: '2024-01-01T10:00:00', bpm: 60 },
            { timestamp: '', bpm: 2 },
            { timestamp: '2024-01-01T10:05:00', bpm: 61 },
        ];
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', hr: items }], 'hr');
        expect(out.data.map(p => p.hr)).toEqual([60, 61]);
    });

    test('samples without timestamps give an empty chart and a warning', () => {
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', hr: [60, 61, 62] }], 'hr');
        expect(out.data).toEqual([]);
        expect(out.isIntraday).toBe(true);
        expect(warn).toHaveBeenCalledOnce();
    });

    test('an empty sample list gives an empty chart (the widget says "No data")', () => {
        vi.spyOn(console, 'warn').mockImplementation(() => {});
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', hr: [] }], 'hr', null, '2024-01-01', '2024-01-01');
        expect(out.data).toEqual([]);
    });

    test('a datetime end is used as is, a date end means the end of that day', () => {
        const items = [{ timestamp: '2024-01-01T10:00:00', bpm: 60 }];
        const rows = [{ date: '2024-01-01', hr: items }];
        const exact = normalizeTimeSeriesData(rows, 'hr', null, '2024-01-01T09:50:00', '2024-01-01T10:10:00');
        expect(exact.data.map(p => p.hr)).toEqual([null, null, 60, null, null]);
    });

    test('flat rows (one sample per row, from heart_rate) are read as intraday', () => {
        const data: DatedRow[] = [
            { date: '2024-01-01T10:00:00', heart_rate: 60 },
            { date: '2024-01-01T10:05:00', heart_rate: null },
            { date: '2024-01-01T10:10:00', heart_rate: 64 },
        ];
        const out = normalizeTimeSeriesData(data, 'heart_rate');
        expect(out.isIntraday).toBe(true);
        expect(out.data.map(p => p.heart_rate)).toEqual([60, null, 64]);
        expect(out.currentDay).toBe('2024-01-01T10:10:00');
        expect(out.totalDays).toBe(3);
    });

    test('the grid widens so a long range stays near 2000 points', () => {
        const data: DatedRow[] = [
            { date: '2024-01-01T00:00:00', heart_rate: 60 },
            { date: '2024-01-31T00:00:00', heart_rate: 70 },
        ];
        // 30 days / 2000 points = 21.6 min, so the next step up is 30 min.
        const out = normalizeTimeSeriesData(data, 'heart_rate');
        expect(out.data).toHaveLength(30 * 48 + 1);
        expect(new Date(out.data[1].date).getTime() - new Date(out.data[0].date).getTime()).toBe(30 * MIN);
        expect(out.data[0].heart_rate).toBe(60);
        expect(out.data.at(-1)?.heart_rate).toBe(70);
    });

    test('a date-only range covers that whole local day, 00:00 to 23:55, once', () => {
        const items = [{ timestamp: '2024-01-15T12:00:00', bpm: 60 }];
        const out = normalizeTimeSeriesData([{ date: '2024-01-15', hr: items }], 'hr', null, '2024-01-15', '2024-01-15');
        expect(out.data).toHaveLength(24 * 12);
        expect(out.data[0].date).toBe(localIso(2024, 1, 15, 0, 0));
        expect(out.data.at(-1)?.date).toBe(localIso(2024, 1, 15, 23, 55));
        expect(out.data[12 * 12].hr).toBe(60);
    });

    test('exactly 2000 five-minute steps still use the 5-minute grid', () => {
        const items = [{ timestamp: '2024-01-01T00:00:00', bpm: 60 }];
        const start = new Date(2024, 0, 1);
        const end = new Date(start.getTime() + 2000 * 5 * MIN);
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', hr: items }], 'hr', null,
            start.toISOString(), end.toISOString());
        expect(out.data).toHaveLength(2001);
        expect(new Date(out.data[1].date).getTime() - start.getTime()).toBe(5 * MIN);
    });

    test('on a wider grid each slot shows the sample nearest its time', () => {
        // Samples every 5 minutes whose value is their minute; 30 days of
        // range give a 30-minute grid. Each slot used to take the first
        // sample within half a slot, 15 minutes early: 00:30 showed 15.
        const items = Array.from({ length: 13 }, (_, i) => ({
            timestamp: `2024-01-01T${String(Math.floor(i / 12)).padStart(2, '0')}:${String((i % 12) * 5).padStart(2, '0')}:00`,
            bpm: i * 5,
        }));
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', hr: items }], 'hr', null, '2024-01-01', '2024-01-30');
        expect(new Date(out.data[1].date).getTime() - new Date(out.data[0].date).getTime()).toBe(30 * MIN);
        expect(out.data.slice(0, 4).map(p => p.hr)).toEqual([0, 30, 60, null]);
    });

    test('a sample exactly between two slots is drawn once, in the earlier slot', () => {
        const items = [{ timestamp: '2024-01-01T10:02:30', bpm: 60 }];
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', hr: items }], 'hr', null,
            '2024-01-01T10:00:00', '2024-01-01T10:10:00');
        expect(out.data.map(p => p.hr)).toEqual([60, null, null]);
    });

    test('flat rows whose value is a sample object are read like nested samples', () => {
        const data: DatedRow[] = [
            { date: '2024-01-01T10:00:00', hr: { bpm: 60 } },
            { date: '2024-01-01T10:05:00', hr: { bpm: 61 } },
        ];
        expect(normalizeTimeSeriesData(data, 'hr').data.map(p => p.hr)).toEqual([60, 61]);
    });
});

describe('normalizeTimeSeriesData: malformed rows', () => {
    test('rows without a date (ring_configuration has none) do not crash the chart', () => {
        const rows = [{ date: null, timestamp: null, 'ring_configuration.color': 'silver' }] as unknown as DatedRow[];
        expect(normalizeTimeSeriesData(rows, 'ring_configuration.color')).toEqual({ data: [], isIntraday: false });
        expect(normalizeTimeSeriesData(rows, 'ring_configuration.color', null, '2024-01-01', '2024-01-02').data)
            .toEqual([
                { date: '2024-01-01', value: null, 'ring_configuration.color': null },
                { date: '2024-01-02', value: null, 'ring_configuration.color': null },
            ]);
    });

    test('one row with an unreadable date does not blank the days after it', () => {
        const data: DatedRow[] = [
            { date: '2024-01-01', score: 1 },
            { date: 'garbage', score: 99 },
            { date: '2024-01-02', score: 2 },
            { date: '2024-01-03', score: 3 },
        ];
        expect(normalizeTimeSeriesData(data, 'score').data.map(p => p.score)).toEqual([1, 2, 3]);
    });

    test('an unreadable first date does not throw', () => {
        const data: DatedRow[] = [{ date: 'garbage', score: 99 }, { date: '2024-01-02', score: 2 }];
        expect(normalizeTimeSeriesData(data, 'score').data.map(p => p.score)).toEqual([2]);
    });

    test('years of samples are capped at one point a day, not one every 5 minutes', () => {
        const data: DatedRow[] = [
            { date: '2018-01-01T00:00:00', heart_rate: 60 },
            { date: '2024-01-01T00:00:00', heart_rate: 70 },
        ];
        const out = normalizeTimeSeriesData(data, 'heart_rate');
        // 2191 days; at 5 minutes it was 631,009 points.
        expect(out.data.length).toBeLessThanOrEqual(2192);
        expect(out.data[0].heart_rate).toBe(60);
    });

    test('a first sample without a timestamp does not hide the rest', () => {
        const items = [
            { bpm: 1 },
            { timestamp: '2024-01-01T10:00:00', bpm: 60 },
            { timestamp: '2024-01-01T10:05:00', bpm: 61 },
        ];
        const out = normalizeTimeSeriesData([{ date: '2024-01-01', hr: items }], 'hr');
        expect(out.data.map(p => p.hr)).toEqual([60, 61]);
    });
});
