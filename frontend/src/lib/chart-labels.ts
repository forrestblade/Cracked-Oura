// Labels for the dashboard's chart axes and tooltips. A label is a daily
// row's 'yyyy-MM-dd' or an intraday slot's ISO time (UTC from
// normalizeTimeSeriesData); both are shown in the user's local time.

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;

// A 'yyyy-MM-dd' label as a local date (new Date('yyyy-MM-dd') is UTC).
function localDay(label: string): Date | null {
    const m = DAY.exec(label);
    return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : null;
}

// An ISO date-time label as a Date; parsing turns UTC into local time.
function instant(label: string): Date | null {
    if (!label.includes('T')) return null;
    const date = new Date(label);
    return Number.isNaN(date.getTime()) ? null : date;
}

const pad = (n: number) => n.toString().padStart(2, '0');

/** Axis tick: 'Mar 15' for a day, 'Mar 15, 7:30 AM' for a time. */
export function tickLabel(label: string): string {
    const time = instant(label);
    if (time) {
        return time.toLocaleString('en-US', {
            month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', hour12: true,
        });
    }
    const day = localDay(label);
    if (day) return day.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
    return label;
}

/** Tooltip title: '15.03.2026' for a day, '03/15/2026 7:30 AM' for a time. */
export function tooltipTitle(label: string): string {
    const time = instant(label);
    if (time) {
        const clock = time.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true });
        return `${pad(time.getMonth() + 1)}/${pad(time.getDate())}/${time.getFullYear()} ${clock}`;
    }
    const day = localDay(label);
    if (day) return `${pad(day.getDate())}.${pad(day.getMonth() + 1)}.${day.getFullYear()}`;
    return label;
}
