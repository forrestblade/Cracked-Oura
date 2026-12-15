// lib/data-loads.ts holds the fetches behind useMultiOuraQuery (trend
// widgets) and useOuraData (the dashboard's day). The API is a fake whose
// answers the test releases by hand, so the order they arrive in is chosen
// here, as a slow backend would choose it.
import { afterEach, describe, expect, test, vi } from 'vitest';
import { DAY_RETRY, loadDay, loadMerged, mergeByDate, type QueryRow } from '@/lib/data-loads';

// A promise the test resolves or rejects later.
function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (err: unknown) => void;
    const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
}

// Lets every settled promise run its callbacks.
const flush = () => new Promise((r) => setTimeout(r, 0));

afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
});

describe('mergeByDate', () => {
    test('one row per date, each path under its own name, in date order', () => {
        const rows = mergeByDate([
            { path: 'sleep.score', data: [{ date: '2026-03-02', value: 80 }, { date: '2026-03-01', value: 70 }] },
            { path: 'readiness.score', data: [{ date: '2026-03-01', value: 60 }, { date: '2026-03-03', value: 90 }] },
        ]);
        expect(rows).toEqual([
            { date: '2026-03-01', timestamp: '2026-03-01', 'sleep.score': 70, 'readiness.score': 60 },
            { date: '2026-03-02', timestamp: '2026-03-02', 'sleep.score': 80 },
            { date: '2026-03-03', timestamp: '2026-03-03', 'readiness.score': 90 },
        ]);
    });

    test('samples with times sort by time; no paths give no rows', () => {
        const rows = mergeByDate([{ path: 'heart_rate.bpm', data: [
            { date: '2026-03-01T10:05:00', value: 61 },
            { date: '2026-03-01T09:55:00', value: 59 },
        ] }]);
        expect(rows.map((r) => r['heart_rate.bpm'])).toEqual([59, 61]);
        expect(mergeByDate([])).toEqual([]);
    });
});

describe('loadMerged', () => {
    test('asks for every path with the range and hands over the merged rows', async () => {
        const getQuery = vi.fn(async (path: string): Promise<QueryRow[]> =>
            [{ date: '2026-03-01', value: path.length }]);
        const data = vi.fn();
        loadMerged(['a.x', 'bb.y'], '2026-02-01', '2026-03-01', getQuery, { data, error: vi.fn() });
        await flush();
        expect(getQuery.mock.calls).toEqual([
            ['a.x', '2026-02-01', '2026-03-01'],
            ['bb.y', '2026-02-01', '2026-03-01'],
        ]);
        expect(data).toHaveBeenCalledExactlyOnceWith([
            { date: '2026-03-01', timestamp: '2026-03-01', 'a.x': 3, 'bb.y': 4 },
        ]);
    });

    test('no paths: no requests and no rows', async () => {
        const getQuery = vi.fn();
        const data = vi.fn();
        loadMerged([], undefined, undefined, getQuery, { data, error: vi.fn() });
        await flush();
        expect(getQuery).not.toHaveBeenCalled();
        expect(data).toHaveBeenCalledExactlyOnceWith([]);
    });

    test('one failed path is an error, not a partial chart', async () => {
        const boom = new Error('Failed to fetch query data');
        const getQuery = vi.fn(async (path: string) => {
            if (path === 'b') throw boom;
            return [{ date: '2026-03-01', value: 1 }];
        });
        const data = vi.fn();
        const error = vi.fn();
        loadMerged(['a', 'b'], undefined, undefined, getQuery, { data, error });
        await flush();
        expect(data).not.toHaveBeenCalled();
        expect(error).toHaveBeenCalledExactlyOnceWith(boom);
    });

    test('an answer for a range the widget has left is dropped', async () => {
        // The widget asks for all of history, then the user switches to 7
        // days; the long query answers last.
        const answers = new Map<string | undefined, ReturnType<typeof deferred<QueryRow[]>>>();
        const getQuery = (_path: string, start?: string) => {
            const d = deferred<QueryRow[]>();
            answers.set(start, d);
            return d.promise;
        };
        const data = vi.fn();
        const error = vi.fn();
        const cancelAll = loadMerged(['s'], undefined, undefined, getQuery, { data, error });
        cancelAll();
        loadMerged(['s'], '2026-02-22', '2026-03-01', getQuery, { data, error });

        answers.get('2026-02-22')!.resolve([{ date: '2026-03-01', value: 7 }]);
        await flush();
        answers.get(undefined)!.resolve([{ date: '2020-01-01', value: 1 }]);
        await flush();
        expect(data).toHaveBeenCalledExactlyOnceWith([{ date: '2026-03-01', timestamp: '2026-03-01', s: 7 }]);

        // nor does a late failure of the old one show an error
        const cancelOld = loadMerged(['s'], 'old', undefined, getQuery, { data, error });
        cancelOld();
        answers.get('old')!.reject(new Error('late'));
        await flush();
        expect(error).not.toHaveBeenCalled();
    });
});

describe('loadDay', () => {
    // A fake API: the day dump fails `failures` times, then answers.
    function fakeApi(failures = 0) {
        let calls = 0;
        return {
            getDailyData: vi.fn(async (date: string) => {
                calls++;
                if (calls <= failures) throw new Error('backend not up');
                return { day: date };
            }),
            getQuery: vi.fn(async (path: string): Promise<QueryRow[]> => [{ date: '2026-03-10', value: path }]),
        };
    }

    test('the day dump and a year of the three scores', async () => {
        const api = fakeApi();
        const day = vi.fn();
        const history = vi.fn();
        loadDay('2026-03-10', api, { day, history });
        await flush();
        expect(day).toHaveBeenCalledExactlyOnceWith({ day: '2026-03-10' });
        expect(api.getQuery.mock.calls).toEqual([
            ['sleep.score', '2025-03-10', '2026-03-10'],
            ['activity.score', '2025-03-10', '2026-03-10'],
            ['readiness.score', '2025-03-10', '2026-03-10'],
        ]);
        expect(history).toHaveBeenCalledExactlyOnceWith({
            sleep: [{ date: '2026-03-10', value: 'sleep.score' }],
            activity: [{ date: '2026-03-10', value: 'activity.score' }],
            readiness: [{ date: '2026-03-10', value: 'readiness.score' }],
        });
    });

    test('the day dump is retried a second apart while the backend starts, ten tries at most', async () => {
        vi.useFakeTimers();
        const api = fakeApi(3);
        const day = vi.fn();
        loadDay('2026-03-10', api, { day, history: vi.fn() });
        await vi.advanceTimersByTimeAsync(2999);
        expect(api.getDailyData).toHaveBeenCalledTimes(3);
        expect(day).not.toHaveBeenCalled();
        await vi.advanceTimersByTimeAsync(1);
        expect(api.getDailyData).toHaveBeenCalledTimes(4);
        expect(day).toHaveBeenCalledExactlyOnceWith({ day: '2026-03-10' });

        const down = fakeApi(Infinity);
        loadDay('2026-03-10', down, { day: vi.fn(), history: vi.fn() });
        await vi.advanceTimersByTimeAsync(20_000);
        expect(DAY_RETRY).toEqual({ attempts: 10, delayMs: 1000 });
        expect(down.getDailyData).toHaveBeenCalledTimes(10);
    });

    test('after a move to another day, the old day neither retries nor lands', async () => {
        vi.useFakeTimers();
        // Monday fails while the backend starts; the user moves to Tuesday.
        const api = fakeApi(1);
        const day = vi.fn();
        const history = vi.fn();
        const leaveMonday = loadDay('2026-03-09', api, { day, history });
        await vi.advanceTimersByTimeAsync(0);
        leaveMonday();
        loadDay('2026-03-10', api, { day, history });
        await vi.advanceTimersByTimeAsync(DAY_RETRY.delayMs * 20);
        expect(api.getDailyData.mock.calls).toEqual([['2026-03-09'], ['2026-03-10']]);
        expect(day).toHaveBeenCalledExactlyOnceWith({ day: '2026-03-10' });
        // Monday's history had landed before the move; Tuesday's follows it.
        expect(history).toHaveBeenCalledTimes(2);
        expect(api.getQuery.mock.calls.at(-1)).toEqual(['readiness.score', '2025-03-10', '2026-03-10']);
    });

    test('a slow answer for the day the user left does not replace the new day', async () => {
        const monday = deferred<unknown>();
        const mondayScores = deferred<QueryRow[]>();
        const api = {
            getDailyData: (date: string) => date === '2026-03-09' ? monday.promise : Promise.resolve({ day: date }),
            getQuery: (_path: string, _from?: string, to?: string) =>
                to === '2026-03-09' ? mondayScores.promise : Promise.resolve([{ date: '2026-03-10', value: 1 }]),
        };
        const day = vi.fn();
        const history = vi.fn();
        const leaveMonday = loadDay('2026-03-09', api, { day, history });
        leaveMonday();
        loadDay('2026-03-10', api, { day, history });
        await flush();
        monday.resolve({ day: '2026-03-09' });
        mondayScores.resolve([{ date: '2026-03-09', value: 99 }]);
        await flush();
        expect(day.mock.calls).toEqual([[{ day: '2026-03-10' }]]);
        expect(history).toHaveBeenCalledOnce();
        expect(history.mock.calls[0][0].sleep).toEqual([{ date: '2026-03-10', value: 1 }]);
    });

    test('a failure that arrives after the user left is not retried', async () => {
        vi.useFakeTimers();
        const monday = deferred<unknown>();
        const getDailyData = vi.fn(() => monday.promise);
        const leaveMonday = loadDay('2026-03-09', { getDailyData, getQuery: async () => [] }, { day: vi.fn(), history: vi.fn() });
        leaveMonday();
        monday.reject(new Error('backend not up'));
        await vi.advanceTimersByTimeAsync(20_000);
        expect(getDailyData).toHaveBeenCalledOnce();
    });

    test('a failed history fetch is logged and leaves the day alone', async () => {
        const err = vi.spyOn(console, 'error').mockImplementation(() => {});
        const api = { ...fakeApi(), getQuery: vi.fn(async () => { throw new Error('no'); }) };
        const day = vi.fn();
        const history = vi.fn();
        loadDay('2026-03-10', api, { day, history });
        await flush();
        expect(day).toHaveBeenCalledOnce();
        expect(history).not.toHaveBeenCalled();
        expect(err).toHaveBeenCalledOnce();
    });
});
