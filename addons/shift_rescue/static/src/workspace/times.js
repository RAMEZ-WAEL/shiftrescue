import { deserializeDateTime } from "@web/core/l10n/dates";
import { localization } from "@web/core/l10n/localization";
import { _t } from "@web/core/l10n/translation";

/** The server sends naive UTC strings. Luxon shows them in the user's timezone. */
export function moment(text) {
    return text ? deserializeDateTime(text) : false;
}

export function clock(value) {
    const format = localization.timeFormat.replace(":ss", "").replace("hh", "h");
    return value ? value.toFormat(format) : "";
}

export function day(value) {
    return value
        ? value.toLocaleString({ weekday: "short", day: "numeric", month: "short" })
        : "";
}

export function stamp(value) {
    return value ? `${day(value)}, ${clock(value)}` : "";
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
