import { parseISO, addDays, format, startOfWeek, startOfMonth, startOfYear, differenceInDays } from 'date-fns';
import type { TimeSeriesPoint, NormalizedData } from '@/types/data';

// A row from /api/query: a date plus one value per requested path.
export type DatedRow = { date: string } & Record<string, unknown>;

// One intraday sample as the API nests it (heart rate, HRV, MET and so on).
interface IntradayItem {
    timestamp?: string;
    bpm?: number | null;
    score?: number | null;
    value?: number | null;
    average?: number | null;
}

export type AggregationInterval = 'week' | 'month' | 'year';
export type AggregationMethod = 'avg' | 'median' | 'sum' | 'last';

function toNumber(value: unknown): number | null {
    if (typeof value === 'number' && Number.isFinite(value)) return value;
    if (typeof value === 'string' && value.trim() !== '') {
        const num = Number(value);
        return Number.isFinite(num) ? num : null;
    }
    return null;
}

function summarize(values: number[], method: AggregationMethod): number | null {
    if (!values.length) return null;

    if (method === 'sum') return values.reduce((acc, v) => acc + v, 0);
    if (method === 'avg') return values.reduce((acc, v) => acc + v, 0) / values.length;
    if (method === 'median') {
        const sorted = [...values].sort((a, b) => a - b);
        const mid = Math.floor(sorted.length / 2);
        if (sorted.length % 2 === 0) {
            return (sorted[mid - 1] + sorted[mid]) / 2;
        }
        return sorted[mid];
    }

    // "last" should be handled by caller using timestamp ordering
    return values[values.length - 1];
}

export function pickAutoAggregationInterval(data: TimeSeriesPoint[]): AggregationInterval | null {
    if (!data.length) return null;
    const first = parseISO(data[0].date);
    const last = parseISO(data[data.length - 1].date);
    if (Number.isNaN(first.getTime()) || Number.isNaN(last.getTime())) return null;

    const rangeDays = Math.max(0, differenceInDays(last, first));
    if (rangeDays >= 365 * 5) return 'year';
    if (rangeDays >= 365) return 'month';
    if (rangeDays >= 120) return 'week';
    return null;
}

export function aggregateDailySeries(
    data: TimeSeriesPoint[],
    keys: string[],
    interval: AggregationInterval,
    method: AggregationMethod = 'avg'
): TimeSeriesPoint[] {
    if (!data.length || keys.length === 0) return data;

    const buckets = new Map<string, {
        start: Date;
        values: Record<string, number[]>;
        last: Record<string, { time: number; val: number }>;
    }>();

    for (const point of data) {
        const date = parseISO(point.date);
        if (Number.isNaN(date.getTime())) continue;

        let bucketStart: Date;
        if (interval === 'week') bucketStart = startOfWeek(date, { weekStartsOn: 1 });
        else if (interval === 'month') bucketStart = startOfMonth(date);
        else bucketStart = startOfYear(date);

        for (const key of keys) {
            const rawValue = point[key] ?? (keys[0] === key ? point.value : undefined);
            const value = toNumber(rawValue);
            if (value === null) continue;

            const bucketKey = format(bucketStart, 'yyyy-MM-dd');
            let bucket = buckets.get(bucketKey);
            if (!bucket) {
                bucket = { start: bucketStart, values: {}, last: {} };
                buckets.set(bucketKey, bucket);
            }

            if (!bucket.values[key]) bucket.values[key] = [];
            bucket.values[key].push(value);

            const time = date.getTime();
            const existing = bucket.last[key];
            if (!existing || time >= existing.time) {
                bucket.last[key] = { time, val: value };
            }
        }
    }

    const sortedBuckets = Array.from(buckets.entries())
        .sort((a, b) => a[1].start.getTime() - b[1].start.getTime());

    return sortedBuckets.map(([bucketKey, bucket]) => {
        const aggregated: TimeSeriesPoint = {
            date: bucketKey,
            value: null
        };

        for (const key of keys) {
            const values = bucket.values[key] || [];
            let val: number | null;
            if (method === 'last') {
                val = bucket.last[key]?.val ?? null;
            } else {
                val = summarize(values, method);
            }

            aggregated[key] = val;
            if (key === keys[0]) {
                aggregated.value = val;
            }
        }

        return aggregated;
    });
}

// A row the chart can place: its date is a string parseISO can read.
// ring_configuration rows come back with date null, and a bad date in the
// middle of daily rows would stall the day-filling loop below.
function hasReadableDate(row: DatedRow | null | undefined): row is DatedRow {
    return typeof row?.date === 'string' && !Number.isNaN(parseISO(row.date).getTime());
}

export function normalizeTimeSeriesData(
    data: DatedRow[],
    primaryKey: string,
    selectedDayIndex: number | null = null,
    requestedStart?: string,
    requestedEnd?: string
): NormalizedData {
    data = (data || []).filter(hasReadableDate);
    if (data.length === 0 && (!requestedStart || !requestedEnd)) {
        return { data: [], isIntraday: false };
    }

    // 1. Detect Data Type (Daily vs Intraday)
    let isIntraday = false;
    let isFlatIntraday = false;

    if (data && data.length > 0) {
        let firstVal = data[0][primaryKey];
        if (typeof firstVal === 'string') {
            try { firstVal = JSON.parse(firstVal); } catch { /* not JSON */ }
        }
        const isIntradayNested = Array.isArray(firstVal) || (typeof firstVal === 'object' && firstVal !== null && Array.isArray((firstVal as { items?: unknown }).items));
        isFlatIntraday = data[0]?.date?.includes('T');
        isIntraday = isIntradayNested || isFlatIntraday;
    }

    // --- CASE 1: DAILY DATA ---
    if (!isIntraday) {
        // Sort data by date
        const sorted = [...(data || [])].sort((a, b) => new Date(a.date).getTime() - new Date(b.date).getTime());

        // Boundaries: the requested days, else the data's own first and
        // last day (with no data both were requested, see the top). Any
        // time part is dropped: the daily branch works on whole days only.
        const startDateStr = (requestedStart || sorted[0].date).split('T')[0];
        const endDateStr = (requestedEnd || sorted[sorted.length - 1].date).split('T')[0];

        const filledData: TimeSeriesPoint[] = [];
        let current = parseISO(startDateStr);
        let dataIndex = 0;

        while (true) {
            // Use format to get local date string (matches input)
            const dateStr = format(current, 'yyyy-MM-dd');
            if (dateStr > endDateStr) break;

            const item = sorted[dataIndex];
            const itemDateStr = item ? (item.date.includes('T') ? item.date.split('T')[0] : item.date) : '';

            if (item && itemDateStr === dateStr) {
                // Daily rows are passed through as they came from the API.
                filledData.push(item as TimeSeriesPoint);
                dataIndex++;
                // Handle duplicates if any
                while (sorted[dataIndex] && (sorted[dataIndex].date.includes('T') ? sorted[dataIndex].date.split('T')[0] : sorted[dataIndex].date) === dateStr) {
                    dataIndex++;
                }
            } else {
                // Check if we passed the item (shouldn't happen if sorted)
                if (item && itemDateStr < dateStr) {
                    dataIndex++;
                    continue; // Retry with next item
                }

                // Missing day, insert null
                filledData.push({
                    date: dateStr,
                    value: null,
                    [primaryKey]: null
                });
            }

            // Increment day safely
            current = addDays(current, 1);
        }

        return { data: filledData, isIntraday: false };
    }

    // --- CASE 2: INTRADAY DATA ---
    let rawItems: unknown[] | undefined = [];
    let targetIndex = 0;
    let dayData: Partial<DatedRow> = {};

    if (isFlatIntraday) {
        // Flat data (e.g. heart_rate from useMultiOuraQuery)
        rawItems = data.map((d) => {
            const val = d[primaryKey];
            if (val === undefined || val === null) return null;
            if (typeof val === 'object') return { ...val, timestamp: d.date };
            return { value: val, timestamp: d.date };
        }).filter(Boolean);

        dayData = data[data.length - 1] || {};
    } else {
        // Nested data (e.g. readiness.contributors)
        targetIndex = selectedDayIndex ?? data.length - 1;
        if (targetIndex < 0) targetIndex = 0;
        if (targetIndex >= data.length) targetIndex = data.length - 1;

        dayData = data[targetIndex];
        let val = dayData[primaryKey];
        if (typeof val === 'string') {
            try { val = JSON.parse(val); } catch { /* not JSON */ }
        }
        rawItems = Array.isArray(val) ? val : (val as { items?: unknown[] } | null | undefined)?.items;
    }

    if (!rawItems || !Array.isArray(rawItems)) {
        return { data: [], isIntraday: false };
    }

    // Process Items: Linear Grid Generation
    // We only support timestamped data now. Look at every sample, not just
    // the first: samples without a usable timestamp are dropped below.
    const hasExplicitTimestamp = rawItems.some(
        (item) => typeof item === 'object' && item !== null && 'timestamp' in item
    );
    const chartData: TimeSeriesPoint[] = [];

    if (hasExplicitTimestamp) {
        // 1. Parse all items and sort by time
        const itemsWithTime = rawItems.map((val: unknown) => {
            const obj = typeof val === 'object' && val !== null ? val as IntradayItem : null;
            let time = 0;
            if (obj && obj.timestamp) {
                time = parseISO(obj.timestamp).getTime();
            }

            // Extract numeric value
            let numericVal = val as number | null;
            if (obj) {
                numericVal = obj.bpm ?? obj.score ?? obj.value ?? obj.average ?? null;
            }

            return { time, val: numericVal, original: val };
        }).filter(i => i.time > 0).sort((a, b) => a.time - b.time);

        if (itemsWithTime.length > 0 || (requestedStart && requestedEnd)) {
            // Determine start/end times
            let startTimeMs = itemsWithTime.length > 0 ? itemsWithTime[0].time : 0;
            let endTimeMs = itemsWithTime.length > 0 ? itemsWithTime[itemsWithTime.length - 1].time : 0;

            if (requestedStart) {
                startTimeMs = parseISO(requestedStart).getTime();
            }
            if (requestedEnd) {
                const endDate = parseISO(requestedEnd);
                if (requestedEnd.includes('T')) {
                    // Datetime-precision end (sub-day rolling windows): use as-is
                    endTimeMs = endDate.getTime();
                } else {
                    // Date-only end: end of that day (23:59:59 +)
                    endTimeMs = addDays(endDate, 1).getTime() - 1;
                }
            }

            // If we still don't have valid times (e.g. no data and no requested range), bail
            if (startTimeMs === 0 || endTimeMs === 0) return { data: [], isIntraday: false };

            const totalDuration = endTimeMs - startTimeMs;


            // Adaptive Downsampling
            const MAX_POINTS = 2000;
            const minInterval = totalDuration / MAX_POINTS;

            // Define available intervals (ms)
            const INTERVALS = [
                5 * 60 * 1000,        // 5 mins
                15 * 60 * 1000,       // 15 mins
                30 * 60 * 1000,       // 30 mins
                60 * 60 * 1000,       // 1 hour
                4 * 60 * 60 * 1000,   // 4 hours
                12 * 60 * 60 * 1000,  // 12 hours
                24 * 60 * 60 * 1000   // 1 day
            ];

            // Find smallest interval that keeps points under MAX_POINTS; past
            // about 5.5 years even a day is too fine, so use a day anyway.
            let INTERVAL = INTERVALS[INTERVALS.length - 1];
            for (const interval of INTERVALS) {
                if (interval >= minInterval) {
                    INTERVAL = interval;
                    break;
                }
            }

            let itemIndex = 0;

            // 2. Iterate from start to end, one slot per INTERVAL. Slot t
            // owns the samples in (t - INTERVAL/2, t + INTERVAL/2] and shows
            // the one nearest t.
            for (let t = startTimeMs; t <= endTimeMs; t += INTERVAL) {
                let foundItem = null;

                // Skip samples that belong to earlier slots
                while (itemIndex < itemsWithTime.length && itemsWithTime[itemIndex].time <= t - INTERVAL / 2) {
                    itemIndex++;
                }

                // The first sample left can be almost half a slot early (on a
                // 30-minute grid, 15 minutes); move on to the nearest one.
                let nearest = itemIndex;
                while (
                    nearest + 1 < itemsWithTime.length &&
                    Math.abs(itemsWithTime[nearest + 1].time - t) < Math.abs(itemsWithTime[nearest].time - t)
                ) {
                    nearest++;
                }

                if (nearest < itemsWithTime.length && Math.abs(itemsWithTime[nearest].time - t) <= INTERVAL / 2) {
                    foundItem = itemsWithTime[nearest];
                }

                if (foundItem) {
                    chartData.push({
                        date: new Date(t).toISOString(),
                        value: foundItem.val,
                        [primaryKey]: foundItem.val
                    });
                } else {
                    // Insert null for missing interval to maintain linearity
                    chartData.push({
                        date: new Date(t).toISOString(),
                        value: null,
                        [primaryKey]: null
                    });
                }
            }
        }
    } else {
        console.warn("normalizeTimeSeriesData: Intraday data missing timestamps", rawItems);
    }

    return {
        data: chartData,
        isIntraday: true,
        currentDay: dayData.date,
        currentIndex: targetIndex,
        totalDays: data.length
    };
}
