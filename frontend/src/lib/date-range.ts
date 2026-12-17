import { subDays, addDays, subYears, format, parseISO } from 'date-fns';
import type { DateRange } from '@/types';
import { isIntradayKey } from '@/lib/utils';

/** What a trend widget asks /api/query for. */
export interface ResolvedRange {
    startDate?: string;
    endDate?: string;
    // Exact datetime bounds (ISO) for sub-day rolling windows
    windowStart?: string;
    windowEnd?: string;
}

export interface RangeInput {
    dateRange?: DateRange;
    /** The dashboard's selected date, 'yyyy-MM-dd' (may carry a time). */
    date: string;
    dataKey?: string;
    chartType?: 'area' | 'bar' | 'table';
    /** The current time; passed in so the result depends on nothing else. */
    now: Date;
}

/** True for a relative window measured in hours or minutes. */
export function isSubDayWindow(dr?: DateRange): boolean {
    return dr?.type === 'relative' && !!dr.value &&
        (dr.unit === 'hours' || dr.unit === 'minutes');
}

/**
 * The "now" a trend widget hands resolveDateRange. Sub-day windows get the
 * exact time `nowMs`; every other range depends only on the local day, so it
 * gets the start of `today` ('yyyy-MM-dd'), which the widget updates at local
 * midnight. That way the range moves when the day does, even for a user who
 * sits on a picked day and so sees no other change at midnight.
 */
export function rangeNow(dateRange: DateRange | undefined, nowMs: number, today: string): Date {
    return isSubDayWindow(dateRange) ? new Date(nowMs) : parseISO(today);
}

/**
 * Turns a widget's date-range setting into the day bounds to fetch (and,
 * for sub-day windows, the exact window to trim to).
 */
export function resolveDateRange({ dateRange, date, dataKey, chartType = 'area', now }: RangeInput): ResolvedRange {
    const primaryKey = dataKey || '';
    if (primaryKey && isIntradayKey(primaryKey)) {
        // Force date-only format to avoid start_datetime/end_datetime queries which cause freezes
        const dateOnly = date.split('T')[0];
        return { startDate: dateOnly, endDate: dateOnly };
    }

    // For Table view, strictly fetch only the selected date to match the UI
    if (chartType === 'table') {
        const dateOnly = date.split('T')[0];
        return { startDate: dateOnly, endDate: dateOnly };
    }

    const rangeType = dateRange?.type || 'default';
    // Local days throughout: toISOString() and new Date('yyyy-MM-dd') are
    // UTC and land on the wrong day east or west of Greenwich.
    const today = format(now, 'yyyy-MM-dd');

    switch (rangeType) {
        case 'custom':
            return {
                startDate: dateRange?.startDate || format(subDays(parseISO(date), 30), 'yyyy-MM-dd'),
                endDate: dateRange?.endDate || date
            };
        case 'relative': {
            const { value, unit, anchor } = dateRange || {};

            let end;
            if (anchor === 'selected_date') {
                end = parseISO(date);
            } else {
                end = now;
            }

            if (value && unit) {
                if (unit === 'hours' || unit === 'minutes') {
                    // Sub-day rolling window: the API filters by whole
                    // days, so fetch every day the window touches (this
                    // handles crossing midnight), then trim to the exact
                    // window via windowStart/windowEnd.
                    const unitMs = unit === 'hours' ? 3_600_000 : 60_000;
                    const endMs = anchor === 'selected_date'
                        // End of the selected day for historical windows
                        ? addDays(parseISO(date.split('T')[0]), 1).getTime() - 1
                        : now.getTime();
                    const startMs = endMs - value * unitMs;
                    return {
                        startDate: format(new Date(startMs), 'yyyy-MM-dd'),
                        endDate: format(new Date(endMs), 'yyyy-MM-dd'),
                        windowStart: new Date(startMs).toISOString(),
                        windowEnd: new Date(endMs).toISOString()
                    };
                }
                let start = end;
                if (unit === 'days') start = subDays(end, value);
                else if (unit === 'weeks') start = subDays(end, value * 7);
                else if (unit === 'months') start = subDays(end, value * 30);
                else if (unit === 'years') start = subYears(end, value);

                return {
                    startDate: format(start, 'yyyy-MM-dd'),
                    endDate: format(end, 'yyyy-MM-dd')
                };
            }

            return {
                startDate: format(subDays(end, 7), 'yyyy-MM-dd'),
                endDate: format(end, 'yyyy-MM-dd')
            };
        }
        case 'selected_day': {
            // Exactly the selected day (defaults to today) — nothing else.
            const dayOnly = (date || today).split('T')[0];
            return { startDate: dayOnly, endDate: dayOnly };
        }
        case 'to_today':
            return {
                startDate: dateRange?.startDate || format(subDays(now, 30), 'yyyy-MM-dd'),
                endDate: today
            };
        case 'all':
            return { startDate: undefined, endDate: undefined };
        case 'last_90':
            return { startDate: format(subDays(now, 90), 'yyyy-MM-dd'), endDate: today };
        case 'last_30':
            return { startDate: format(subDays(now, 30), 'yyyy-MM-dd'), endDate: today };
        default:
            // Default to last 7 days relative to today for new widgets
            return { startDate: format(subDays(now, 7), 'yyyy-MM-dd'), endDate: today };
    }
}

/**
 * First day of the dashboard's year of history: 365 days before the
 * selected day ('yyyy-MM-dd'), counted in local days.
 */
export function historyStart(date: string): string {
    return format(subDays(parseISO(date.split('T')[0]), 365), 'yyyy-MM-dd');
}
