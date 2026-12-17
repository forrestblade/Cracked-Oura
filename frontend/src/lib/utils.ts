import { type ClassValue, clsx } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
    return twMerge(clsx(inputs))
}

// Columns that hold a day's samples rather than one value per day
// (backend/src/models.py: sleep_session hr_data, hrv_data, movement_30_sec,
// sleep_phase_*; activity class_5_min, met, stress). Matched as whole path
// parts: a substring test also caught daily numbers such as
// activity.average_met, activity.target_meters and readiness.stress_high.
const INTRADAY_PARTS = new Set(['hr_data', 'hrv_data', 'class_5_min', 'met', 'stress']);
const INTRADAY_PREFIXES = ['movement', 'sleep_phase', 'hypnogram'];

export function isIntradayKey(key: string): boolean {
    if (!key) return false;
    const parts = key.toLowerCase().split('.');
    // resilience.stress is one number a day.
    if (parts[0] === 'resilience') return false;
    return parts.some((part) =>
        INTRADAY_PARTS.has(part) || INTRADAY_PREFIXES.some((prefix) => part.startsWith(prefix)));
}
