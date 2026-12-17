// lib/chart-labels.ts: chart axis and tooltip labels. Intraday slots come
// out of normalizeTimeSeriesData as UTC ISO strings; the user must see
// their own clock, so expectations are built from local wall-clock times
// and must hold in any TZ (CI runs UTC, Los Angeles and Auckland).
import { describe, expect, test } from 'vitest';
import { tickLabel, tooltipTitle } from '@/lib/chart-labels';
import { normalizeTimeSeriesData } from '@/lib/data-processing';

// The UTC ISO string normalizeTimeSeriesData writes for a local time.
function slot(y: number, mo: number, d: number, h: number, mi: number): string {
    return new Date(y, mo - 1, d, h, mi).toISOString();
}

// toLocaleString may put a narrow no-break space before AM/PM.
const plain = (s: string) => s.replace(/\s/g, ' ');

describe('tickLabel', () => {
    test('a day reads as month and day', () => {
        expect(tickLabel('2026-03-15')).toBe('Mar 15');
        expect(tickLabel('2026-01-01')).toBe('Jan 1');
    });

    test('an intraday slot reads as the local date and time, not the UTC string', () => {
        expect(plain(tickLabel(slot(2026, 3, 15, 7, 30)))).toBe('Mar 15, 7:30 AM');
        // Late evening: the UTC day is already the next one west of Greenwich.
        expect(plain(tickLabel(slot(2026, 3, 15, 23, 45)))).toBe('Mar 15, 11:45 PM');
    });

    test('anything else is shown as it is', () => {
        expect(tickLabel('deep sleep')).toBe('deep sleep');
        // has a 'T' but is no time: not "Invalid Date"
        expect(tickLabel('Total')).toBe('Total');
        expect(tickLabel('')).toBe('');
    });
});

describe('tooltipTitle', () => {
    test('a day reads dd.MM.yyyy', () => {
        expect(tooltipTitle('2026-03-05')).toBe('05.03.2026');
    });

    test('an intraday slot reads as local MM/dd/yyyy and time', () => {
        expect(plain(tooltipTitle(slot(2026, 3, 15, 23, 45)))).toBe('03/15/2026 11:45 PM');
    });

    test('anything else is shown as it is', () => {
        expect(tooltipTitle('deep sleep')).toBe('deep sleep');
        expect(tooltipTitle('Total')).toBe('Total');
        expect(tooltipTitle('')).toBe('');
    });
});

describe('intraday bars', () => {
    test('every slot the bar chart gets has a local time label', () => {
        // Heart rate as /api/query returns it: naive local wall-clock times.
        const rows = [
            { date: '2026-03-15T23:00:00', timestamp: '2026-03-15T23:00:00', 'heart_rate.bpm': 55 },
            { date: '2026-03-15T23:05:00', timestamp: '2026-03-15T23:05:00', 'heart_rate.bpm': 57 },
        ];
        const { data, isIntraday } = normalizeTimeSeriesData(rows, 'heart_rate.bpm');
        expect(isIntraday).toBe(true);
        const labels = data.map((p) => plain(tickLabel(p.date)));
        expect(labels).toEqual(['Mar 15, 11:00 PM', 'Mar 15, 11:05 PM']);
    });
});
