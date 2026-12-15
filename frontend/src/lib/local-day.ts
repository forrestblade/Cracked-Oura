import { isSameDay } from 'date-fns';

/**
 * The longest the day watcher sleeps between looks at the clock. A timer set
 * for midnight can come back late (the Mac slept) or point at the wrong
 * moment (the clock or time zone changed), so the watcher also looks once a
 * minute and goes by the calendar day, never by elapsed time.
 */
export const MAX_CHECK_MS = 60_000;

/**
 * Milliseconds from `now` to the next local midnight. Built from the
 * calendar, so a day with a DST change (23 or 25 hours) comes out right.
 */
export function msUntilNextLocalMidnight(now: Date): number {
    const next = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
    return next.getTime() - now.getTime();
}

/**
 * The selected day after the local day changed from `previousToday` to
 * `now`: the user who was looking at today keeps looking at today; a day
 * they picked themselves stays put.
 */
export function followToday(selected: Date, previousToday: Date, now: Date): Date {
    return isSameDay(selected, previousToday) ? now : selected;
}

/**
 * Calls `onNewDay(previousToday, now)` each time the local calendar day
 * changes, as soon after midnight as the timers allow. Returns a stop
 * function.
 */
export function watchLocalDay(onNewDay: (previousToday: Date, now: Date) => void): () => void {
    let today = new Date();
    let timer: ReturnType<typeof setTimeout> | undefined;

    const arm = () => {
        // A few ms past midnight so the callback lands on the new day.
        const wait = Math.min(msUntilNextLocalMidnight(new Date()) + 5, MAX_CHECK_MS);
        timer = setTimeout(check, wait);
    };

    const check = () => {
        const now = new Date();
        if (!isSameDay(now, today)) {
            const previous = today;
            today = now;
            onNewDay(previous, now);
        }
        arm();
    };

    arm();
    return () => clearTimeout(timer);
}
