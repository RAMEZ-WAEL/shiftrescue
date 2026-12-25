import { markRaw } from "@odoo/owl";
import { deserializeDateTime } from "@web/core/l10n/dates";
import { localization } from "@web/core/l10n/localization";
import { _t } from "@web/core/l10n/translation";

export const MINUTE = 60000;
const { DateTime } = luxon;
const known = new Map(); // Large plans repeat the same few hundred times.

/**
 * One set of digits on the whole page. Order names and the server's sentences
 * use 0 to 9, so times do too, also where a language has other digits.
 */
export function plain(value) {
    return value ? markRaw(value.reconfigure({ numberingSystem: "latn" })) : value;
}

/** The server sends naive UTC strings. Luxon shows them in the user's timezone. */
export function moment(text) {
    if (!text) {
        return false;
    }
    if (!known.has(text)) {
        if (known.size > 5000) {
            known.clear();
        }
        known.set(text, plain(deserializeDateTime(text)));
    }
    return known.get(text);
}

export function fromMillis(value) {
    return plain(DateTime.fromMillis(value));
}

/** Keeps a name or a time in one piece where the text runs from right to left. */
export function whole(text) {
    return localization.direction === "rtl" && text ? `\u2068${text}\u2069` : text;
}

export function clock(value) {
    const format = localization.timeFormat.replace(":ss", "").replace("hh", "h");
    return value ? whole(value.toFormat(format)) : "";
}

export function day(value) {
    return value
        ? value.toLocaleString({ weekday: "short", day: "numeric", month: "short" })
        : "";
}

export function stamp(value) {
    return value ? _t("%(day)s, %(time)s", { day: day(value), time: clock(value) }) : "";
}

export function sameDay(a, b) {
    return a && b && a.hasSame(b, "day");
}

/** "09:00 to 10:30", with dates when asked or when the period crosses midnight. */
export function span(start, end, withDay = false) {
    if (!start || !end) {
        return "";
    }
    const crosses = !sameDay(start, end) && end.diff(start).toMillis() > 0;
    return _t("%(start)s to %(end)s", {
        start: withDay || crosses ? stamp(start) : clock(start),
        end: crosses ? stamp(end) : clock(end),
    });
}

/** Minutes as people say them: "45 min", "2 h", "3 h 30 min". */
export function duration(minutes) {
    const hours = Math.floor(minutes / 60);
    const rest = Math.round(minutes % 60);
    if (!hours) {
        return _t("%s min", rest);
    }
    return rest ? _t("%(hours)s h %(minutes)s min", { hours, minutes: rest }) : _t("%s h", hours);
}

/** Seconds since a server time, by the browser's clock. */
export function secondsSince(text) {
    return Math.round((Date.now() - moment(text).toMillis()) / 1000);
}
