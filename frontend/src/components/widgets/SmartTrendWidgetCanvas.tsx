import { useState, useMemo, useEffect } from 'react';
import { useMultiOuraQuery } from '@/hooks/useMultiOuraQuery';
import { TrendChartCanvas } from './TrendChartCanvas';
import { BarChartCanvas } from './BarChartCanvas';
import { TableWidget } from './TableWidget';
import type { WidgetInstance } from '@/types';

import { isIntradayKey } from "@/lib/utils";
import { isSubDayWindow as isSubDayRange, rangeNow, resolveDateRange } from '@/lib/date-range';
import { useLocalDay } from '@/hooks/useLocalDay';
import { aggregateDailySeries, normalizeTimeSeriesData, pickAutoAggregationInterval } from '@/lib/data-processing';

interface SmartTrendWidgetCanvasProps {
    widget: WidgetInstance;
    date: string; // End date

    chartType?: 'area' | 'bar' | 'table';
    onUpdate?: (updates: Partial<WidgetInstance>) => void;
}

export function SmartTrendWidgetCanvas({ widget, date, chartType = 'area' }: SmartTrendWidgetCanvasProps) {
    const dr = widget.config.dateRange;
    const isSubDayWindow = isSubDayRange(dr);

    // Rolling sub-day windows: advance "now" every minute so the window
    // slides forward and fresh data is fetched without a remount.
    const [nowTick, setNowTick] = useState(() => Date.now());
    useEffect(() => {
        if (!isSubDayWindow) return;
        const id = setInterval(() => setNowTick(Date.now()), 60_000);
        return () => clearInterval(id);
    }, [isSubDayWindow]);

    // Local day, updated at midnight: "last N days" ranges end on today, and
    // a user sitting on a picked day sees no other change at midnight.
    const today = useLocalDay();

    // Calculate date range based on config. Sub-day windows use the minute
    // tick as "now"; other ranges use the local day (see rangeNow).
    const { startDate, endDate, windowStart, windowEnd } = useMemo(() => resolveDateRange({
        dateRange: dr,
        date,
        dataKey: widget.config.dataKey,
        chartType,
        now: rangeNow(dr, nowTick, today),
    }), [dr, date, widget.config.dataKey, nowTick, chartType, today]);

    // Determine keys to fetch
    const keysToFetch = useMemo(() => {
        if (widget.config.dataKeys && widget.config.dataKeys.length > 0) {
            return widget.config.dataKeys;
        }
        return widget.config.dataKey ? [widget.config.dataKey] : [];
    }, [widget.config.dataKeys, widget.config.dataKey]);

    // For rolling windows, refetch every minute (nowTick changes but the
    // whole-day fetch params usually don't — refreshKey forces the refetch).
    const { data, loading, error } = useMultiOuraQuery(
        keysToFetch, startDate, endDate,
        isSubDayWindow ? Math.floor(nowTick / 60_000) : 0
    );

    // Intraday Logic (Simplified for Canvas Test)
    const [selectedDayIndex] = useState<number | null>(null);

    const processedData = useMemo(() => {
        if (keysToFetch.length === 0) return { data: [], isIntraday: false };

        const primaryKey = keysToFetch[0];
        // Heuristic: If we are plotting sleep (hypnogram or detailed sleep), we want the chart
        // to only show the "in-bed" period, not the full 24h day with empty space.
        // Passing undefined for start/end lets normalizeTimeSeriesData use the data's own timestamps.
        const isSleepDetailed = (primaryKey.includes('sleep') || primaryKey.includes('hypnogram')) && isIntradayKey(primaryKey);

        return normalizeTimeSeriesData(
            data,
            primaryKey,
            selectedDayIndex,
            isSleepDetailed ? undefined : (windowStart ?? startDate),
            isSleepDetailed ? undefined : (windowEnd ?? endDate)
        );
    }, [data, selectedDayIndex, keysToFetch, startDate, endDate, windowStart, windowEnd]);

    // Sub-day rolling windows: trim to the EXACT window on both ends — the
    // API only supports whole-day bounds, and without the upper bound the
    // chart pads empty future slots out to midnight.
    const timeFilteredData = useMemo(() => {
        if (!windowStart || !windowEnd) return processedData;
        const startMs = new Date(windowStart).getTime();
        const endMs = new Date(windowEnd).getTime();
        return {
            ...processedData,
            data: processedData.data.filter((p) => {
                const t = new Date(p.date).getTime();
                return !isNaN(t) && t >= startMs && t <= endMs;
            })
        };
    }, [processedData, windowStart, windowEnd]);

    const aggregatedData = useMemo(() => {
        if (!timeFilteredData.data.length) return timeFilteredData;
        if (timeFilteredData.isIntraday) return timeFilteredData;

        const rangeType = widget.config.dateRange?.type;
        if (rangeType !== 'all') return timeFilteredData;

        const interval = pickAutoAggregationInterval(timeFilteredData.data);
        if (!interval) return timeFilteredData;

        return {
            ...timeFilteredData,
            data: aggregateDailySeries(timeFilteredData.data, keysToFetch, interval, 'avg')
        };
    }, [timeFilteredData, keysToFetch, widget.config.dateRange?.type]);

    if (keysToFetch.length === 0) {
        return (
            <div className="flex flex-col items-center justify-center h-full text-muted-foreground p-4 text-center">
                <span className="text-sm font-medium">No data selected</span>
                <span className="text-xs opacity-70 mt-1">Edit widget to select data</span>
            </div>
        );
    }

    // Only block the UI on the FIRST load — rolling-window refetches (every
    // minute) keep showing the previous chart instead of flashing "Loading".
    if (loading && data.length === 0) return <div className="flex items-center justify-center h-full text-xs text-muted-foreground">Loading...</div>;
    if (error) return <div className="flex items-center justify-center h-full text-xs text-destructive">Error: {error}</div>;

    if (aggregatedData.data.length === 0) {
        return (
            <div className="flex flex-col items-center justify-center h-full text-muted-foreground p-4 text-center">
                <span className="text-sm font-medium">No data for this period</span>
                <span className="text-xs opacity-70 mt-1">Try selecting a different date range</span>
            </div>
        );
    }



    return (
        <div className="h-full flex flex-col relative group">
            {chartType === 'bar' ? (
                <BarChartCanvas
                    data={aggregatedData.data}
                    dataKey={keysToFetch[0]}
                    categoryKey="date"
                    color={widget.config.color || '#8AB4F8'}
                />
            ) : chartType === 'table' ? (
                <TableWidget
                    data={aggregatedData.data}
                    dataKeys={keysToFetch}
                    selectedDate={date}
                />
            ) : (
                <TrendChartCanvas
                    data={aggregatedData.data}
                    dataKey={keysToFetch[0]}
                    dataKeys={keysToFetch}
                    title={widget.title}
                    color={widget.config.color || '#8AB4F8'}
                    showPoints={widget.config.showPoints}
                />
            )}

        </div>
    );
}
