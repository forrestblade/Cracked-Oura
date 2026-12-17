import { useState, useEffect } from 'react';

import { api } from "@/lib/api";
import { loadMerged, type MergedRow } from "@/lib/data-loads";
import { useRefreshTick } from './useRefreshTick';

export function useMultiOuraQuery(paths: string[], startDate?: string, endDate?: string, refreshKey: number = 0) {
    const [data, setData] = useState<MergedRow[]>([]);
    // True until the first answer (rows or an error); the widget shows its
    // spinner only while it has no rows, so later refreshes stay silent.
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const tick = useRefreshTick();

    // Stable key so the effect only re-runs when the actual path list changes,
    // not when the caller passes a new array identity each render.
    const pathsKey = JSON.stringify(paths ?? []);

    // No paths: loadMerged asks for nothing and hands over no rows. The
    // effect returns loadMerged's cancel, so an answer for paths or a range
    // the widget has left never lands.
    useEffect(() => loadMerged(JSON.parse(pathsKey), startDate, endDate, api.getQuery, {
        data: (rows) => {
            setData(rows);
            setError(null);
            setLoading(false);
        },
        error: (err) => {
            setError(err instanceof Error ? err.message : 'Unknown error');
            console.error("Multi Query Error:", err);
            setLoading(false);
        },
    }), [pathsKey, startDate, endDate, refreshKey, tick]);

    return { data, loading, error };
}
