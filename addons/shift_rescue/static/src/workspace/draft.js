import { serializeDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { fromMillis, moment } from "./times";

export const LARGEST_LIMIT = 250;
const text = (value) => (value ? serializeDateTime(value) : false);

/** The planner's unsaved edits on top of the saved scenario. */
export class RescueDraft {
    data = null;
    edits = {};
    locks = {};
    periods = false; // Edited copy of the other stops and assumptions, or false.
    added = 0;

    undo() {
        this.edits = {};
        this.locks = {};
        this.periods = false;
    }

    get values() {
        const { outage, max_changes } = this.data.scenario;
        return {
            center: outage ? outage.center_id : false,
            start: outage ? moment(outage.start) : false,
            end: outage ? moment(outage.end) : false,
            limit: max_changes,
            ...this.edits,
        };
    }

    edit(values) {
        Object.assign(this.edits, values);
    }

    isLocked(line) {
        return this.locks[line.id] ?? line.locked;
    }

    // -- other stops and extra time ------------------------------------------------
    get rows() {
        return (
            this.periods ||
            this.data.scenario.periods.map((row) => ({
                key: `saved-${row.id}`,
                id: row.id,
                kind: row.kind,
                center: row.center_id,
                name: row.center,
                start: moment(row.start),
                end: moment(row.end),
            }))
        );
    }

    addRow(kind) {
        const key = `new-${++this.added}`;
        this.periods = [...this.rows, { key, id: false, kind, center: false, ...this.usual(kind) }];
        return key;
    }

    editRow(key, values) {
        this.periods = this.rows.map((row) => (row.key === key ? { ...row, ...values } : row));
    }

    removeRows(matches) {
        this.periods = this.rows.filter((row) => !matches(row));
    }

    /** Another stop starts like the main one. Extra time starts when the day ends. */
    usual(kind) {
        const { start, end } = this.values;
        const base = start || moment(this.data.scenario.horizon.start);
        if (kind === "stop") {
            return { start: base, end: end || base.plus({ hours: 1 }) };
        }
        const ends = (this.data.run?.centers || [])
            .flatMap((center) => center.windows.map((window) => moment(window.end)))
            .filter((value) => value > base && value.hasSame(base, "day"));
        const close = ends.length ? fromMillis(Math.max(...ends)) : end || base;
        return { start: close, end: close.plus({ hours: 2 }) };
    }

    /** Extra time outside the planning window counts only when the window grows with it. */
    get window() {
        const { start, end } = this.data.scenario.horizon;
        const extra = this.rows.filter((row) => row.kind === "extra" && row.start && row.end);
        return {
            start: fromMillis(Math.min(moment(start), ...extra.map((row) => row.start))),
            end: fromMillis(Math.max(moment(end), ...extra.map((row) => row.end))),
        };
    }

    get windowGrows() {
        const { start, end } = this.data.scenario.horizon;
        return +this.window.start < +moment(start) || +this.window.end > +moment(end);
    }

    // -- what the server gets --------------------------------------------------------

    /** Something to correct before the server is asked. */
    get problem() {
        const { limit } = this.values;
        if (!Number.isInteger(limit) || limit < 0 || limit > LARGEST_LIMIT) {
            return _t("Enter a whole number of changes from 0 to %s.", LARGEST_LIMIT);
        }
        if (this.rows.some((row) => !row.center)) {
            return _t("Choose a station in every row, or remove the row.");
        }
        if (this.rows.some((row) => !row.start || !row.end || row.end <= row.start)) {
            return _t("Every period must end after it starts.");
        }
        return "";
    }

    /** Only the inputs that differ from the saved scenario. */
    get changes() {
        const { scenario, lines } = this.data;
        const { outage, max_changes } = scenario;
        const { center, start, end, limit } = this.values;
        const vals = {};
        if (center !== (outage ? outage.center_id : false)) {
            vals.workcenter_id = center;
        }
        if (center) {
            if (text(start) !== (outage ? outage.start : false)) {
                vals.outage_start = text(start);
            }
            if (text(end) !== (outage ? outage.end : false)) {
                vals.outage_end = text(end);
            }
        } else if (outage) {
            Object.assign(vals, { outage_start: false, outage_end: false });
        }
        if (limit !== max_changes) {
            vals.max_changes = limit;
        }
        if (this.windowGrows) {
            vals.horizon_start = text(this.window.start);
            vals.horizon_end = text(this.window.end);
        }
        const locks = lines
            .filter((line) => this.isLocked(line) !== line.locked)
            .map((line) => [1, line.id, { locked: !line.locked }]);
        if (locks.length) {
            vals.line_ids = locks;
        }
        const periods = this.periodCommands;
        if (periods.length) {
            vals.period_ids = periods;
        }
        return vals;
    }

    get periodCommands() {
        if (!this.periods) {
            return [];
        }
        const saved = new Map(this.data.scenario.periods.map((row) => [row.id, row]));
        const kept = new Set(this.periods.map((row) => row.id));
        const commands = [...saved.keys()].filter((id) => !kept.has(id)).map((id) => [2, id, 0]);
        for (const row of this.periods) {
            const old = saved.get(row.id);
            const now = {
                kind: row.kind,
                workcenter_id: row.center,
                date_start: text(row.start),
                date_end: text(row.end),
            };
            if (!old) {
                commands.push([0, 0, now]);
            } else if (
                old.center_id !== now.workcenter_id ||
                old.start !== now.date_start ||
                old.end !== now.date_end
            ) {
                commands.push([1, row.id, now]);
            }
        }
        return commands;
    }

    get dirty() {
        return Boolean(this.problem) || Object.keys(this.changes).length > 0;
    }
}

