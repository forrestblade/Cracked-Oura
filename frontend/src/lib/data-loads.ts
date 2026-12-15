// The fetches behind the data hooks, kept free of React so the unit tests
// can drive them (frontend/tests/data-loads.test.ts). Each load returns a
// cancel function, which the hook's effect returns: once a widget asks for
// another day or range, a late answer to the old request is dropped instead
// of overwriting the new one.
import { historyStart } from '@/lib/date-range';

/** /api/query for one path: one row per day (or sample) with its value. */
export type GetQuery = (path: string, startDate?: string, endDate?: string) => Promise<unknown>;

export interface QueryRow {
    date: string;
    value: unknown;
}

export type MergedRow = { date: string; timestamp: string } & Record<string, unknown>;

/**
 * One row per date with each path's value under the path's name, in date
 * order. `timestamp` repeats the date for the charts.
 */
export function mergeByDate(results: { path: string; data: QueryRow[] }[]): MergedRow[] {
    const merged = new Map<string, MergedRow>();
    for (const { path, data } of results) {
        for (const item of data) {
            let row = merged.get(item.date);
            if (!row) {
                row = { date: item.date, timestamp: item.date };
                merged.set(item.date, row);
            }
            row[path] = item.value;
        }
    }
    return Array.from(merged.values()).sort((a, b) =>
        new Date(a.date).getTime() - new Date(b.date).getTime()
    );
}

/** Fetches every path in parallel and hands over the merged rows. */
export function loadMerged(
    paths: string[],
    startDate: string | undefined,
    endDate: string | undefined,
    getQuery: GetQuery,
    on: { data: (rows: MergedRow[]) => void; error: (err: unknown) => void },
): () => void {
    let cancelled = false;
    Promise.all(paths.map(async (path) => ({
        path,
        data: await getQuery(path, startDate, endDate) as QueryRow[],
    }))).then(
        (results) => { if (!cancelled) on.data(mergeByDate(results)); },
        (err) => { if (!cancelled) on.error(err); },
    );
    return () => { cancelled = true; };
}

export interface DayApi {
    getDailyData: (date: string) => Promise<unknown>;
    getQuery: GetQuery;
}

export interface ScoreHistory {
    sleep: QueryRow[];
    activity: QueryRow[];
    readiness: QueryRow[];
}

/** How often and how far apart the day dump is retried (the backend may still be starting). */
export const DAY_RETRY = { attempts: 10, delayMs: 1000 };

/**
 * The dashboard's day: the dump from /api/days/{date}, retried while the
 * backend starts, and a year of sleep, activity and readiness scores for
 * the heatmaps.
 */
export function loadDay(
    date: string,
    api: DayApi,
    on: { day: (dump: unknown) => void; history: (history: ScoreHistory) => void },
): () => void {
    let cancelled = false;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let attempts = 0;

    const fetchDay = () => {
        api.getDailyData(date).then(
            (dump) => { if (!cancelled) on.day(dump); },
            () => {
                attempts++;
                if (!cancelled && attempts < DAY_RETRY.attempts) {
                    retry = setTimeout(fetchDay, DAY_RETRY.delayMs);
                }
            },
        );
    };
    fetchDay();

    const from = historyStart(date);
    Promise.all([
        api.getQuery('sleep.score', from, date),
        api.getQuery('activity.score', from, date),
        api.getQuery('readiness.score', from, date),
    ]).then(
        ([sleep, activity, readiness]) => {
            if (!cancelled) {
                on.history({
                    sleep: sleep as QueryRow[],
                    activity: activity as QueryRow[],
                    readiness: readiness as QueryRow[],
                });
            }
        },
        (err) => console.error('Error fetching history:', err),
    );

    return () => {
        cancelled = true;
        clearTimeout(retry);
    };
}
