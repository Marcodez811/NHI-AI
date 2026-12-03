/**
 * Server times, read and shown the same way everywhere.
 *
 * The database stores UTC in `timestamp without time zone` columns, so the API sends times like
 * `2026-12-03T03:51:12` with no offset. `new Date()` would read those as the viewer's local time
 * (showing 03:51 in Taiwan instead of 11:51), so an offset-less time is read as UTC here.
 * Formatting is pinned to Taiwan time so the server render (container clock is UTC) and the
 * browser agree.
 */

const APP_TIME_ZONE = "Asia/Taipei";

const HAS_OFFSET = /(?:Z|[+-]\d{2}:?\d{2})$/i;
const ISO_DATE_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;

/** Parses an API time; an ISO date-time without an offset is UTC. */
export function parseServerTime(value?: string | null): Date | null {
    if (!value) return null;
    const text = value.trim();
    const date = new Date(ISO_DATE_TIME.test(text) && !HAS_OFFSET.test(text) ? `${text}Z` : text);
    return Number.isNaN(date.getTime()) ? null : date;
}

/** Milliseconds since the epoch, or NaN when the value is missing or invalid. */
export function serverTimeMs(value?: string | null): number {
    return parseServerTime(value)?.getTime() ?? Number.NaN;
}

/** Formats with Taiwan time, whatever machine runs the code. */
export function formatInAppZone(date: Date, options: Intl.DateTimeFormatOptions): string {
    return new Intl.DateTimeFormat("zh-TW", { timeZone: APP_TIME_ZONE, ...options }).format(date);
}

/** The Taiwan calendar parts of a date (month is 1-based). */
export function appZoneParts(date: Date): { year: number; month: number; day: number; hour: number; minute: number } {
    const parts = new Intl.DateTimeFormat("en-US", {
        timeZone: APP_TIME_ZONE, year: "numeric", month: "numeric", day: "numeric",
        hour: "numeric", minute: "numeric", hourCycle: "h23",
    }).formatToParts(date);
    const get = (type: Intl.DateTimeFormatPartTypes) => Number(parts.find((part) => part.type === type)?.value);
    return { year: get("year"), month: get("month"), day: get("day"), hour: get("hour"), minute: get("minute") };
}
