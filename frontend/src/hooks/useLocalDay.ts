import { useEffect, useState } from 'react';
import { format } from 'date-fns';
import { watchLocalDay } from '@/lib/local-day';

/**
 * Today's local date ('yyyy-MM-dd'), updated just after each local midnight
 * (and within a minute of a clock or time-zone jump). The logic lives in
 * lib/local-day.ts, which is unit-tested; this hook only keeps it in state.
 */
export function useLocalDay(): string {
    const [today, setToday] = useState(() => format(new Date(), 'yyyy-MM-dd'));
    useEffect(() => watchLocalDay((_previous, now) => setToday(format(now, 'yyyy-MM-dd'))), []);
    return today;
}
