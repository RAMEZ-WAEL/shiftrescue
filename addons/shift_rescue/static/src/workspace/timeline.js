import { Component, onWillRender } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { clock, day, moment, sameDay, span } from "./times";

const TICK_MINUTES = [15, 30, 60, 120, 240, 480, 1440];
const MAX_TICKS = 12;
const SHORTEST_BAR_PX = 72;
const LETTER_PX = 7; // Generous label width, used to stack due times that are close.

/** Original and proposed slots per work center, drawn from server times only. */
export class RescueTimeline extends Component {
    static template = "shift_rescue.Timeline";
    static props = {
        run: Object,
        candidate: { type: [Object, Boolean], optional: true },
        selected: { type: [String, Boolean], optional: true },
        onSelect: Function,
    };

    setup() {
        onWillRender(() => {
            this.axis = this.makeAxis();
            this.ticks = this.makeTicks();
            this.dues = this.makeDues();
            this.centers = this.makeCenters();
        });
    }

    /** One axis for every option, so bars do not jump when the limit changes. */
    makeAxis() {
        const run = this.props.run;
        const slots = run.candidates.flatMap((option) => Object.values(option.slots || {}));
        const dues = run.orders.map((order) => order.due).filter((due) => due <= run.horizon.end);
        const stops = run.outage ? [run.outage] : [];
        // Server strings share one format, so they sort by time.
        const starts = [...run.operations, ...slots, ...stops].map((row) => row.start).sort();
        const ends = [...run.operations, ...slots, ...stops].map((row) => row.end);
        const from = moment(starts[0]).startOf("hour");
        const last = moment([...ends, ...dues].sort().at(-1));
        const hour = last.startOf("hour");
        const to = +hour === +last ? hour : hour.plus({ hours: 1 });
        const shortest = Math.min(
            ...run.operations.map((op) => moment(op.end) - moment(op.start))
        );
        const at = (value) => (100 * (value - from)) / (to - from);
        const width = Math.min(8000, Math.round(((to - from) / shortest) * SHORTEST_BAR_PX));
        return { from, to, at, width };
    }

    makeTicks() {
        const { from, to, at } = this.axis;
        const minutes = (to - from) / 60000;
        const step = TICK_MINUTES.find((size) => minutes / size <= MAX_TICKS) || 1440;
        const ticks = [];
        let value = step === 1440 ? from.startOf("day") : from;
        for (; value < to; value = value.plus({ minutes: step })) {
            if (value >= from) {
                const previous = ticks.at(-1)?.value;
                const newDay = step === 1440 || (previous && !sameDay(previous, value));
                ticks.push({
                    key: +value,
                    value,
                    left: at(value),
                    label: newDay ? day(value) : clock(value),
                });
            }
        }
        return ticks;
    }

    makeDues() {
        const { at, to, width } = this.axis;
        const groups = new Map();
        for (const order of this.props.run.orders.filter((row) => moment(row.due) <= to)) {
            const group = groups.get(order.due) || { due: order.due, names: [], late: 0 };
            group.names.push(order.name);
            const outcome = this.props.candidate?.orders?.[order.key];
            group.late = Math.max(group.late, outcome ? outcome.late_minutes : 0);
            groups.set(order.due, group);
        }
        const levels = [];
        return [...groups.values()]
            .sort((a, b) => (a.due < b.due ? -1 : 1))
            .map((group) => {
                const value = moment(group.due);
                const names =
                    group.names.length > 2
                        ? _t("%s orders", group.names.length)
                        : group.names.join(", ");
                let text = _t("%(orders)s due %(time)s", { orders: names, time: clock(value) });
                if (group.late) {
                    text = _t("%(due)s, %(late)s min late", { due: text, late: group.late });
                }
                // Labels near the right edge are written to the left of their line.
                const left = at(value);
                const share = (100 * (text.length * LETTER_PX + 12)) / Math.max(width, 700);
                const flip = left + share > 100;
                const [first, last] = flip ? [left - share, left] : [left, left + share];
                let level = levels.findIndex((taken) =>
                    taken.every(([start, end]) => last <= start || first >= end)
                );
                if (level < 0) {
                    level = levels.push([]) - 1;
                }
                levels[level].push([first, last]);
                return {
                    key: group.due,
                    left,
                    level,
                    flip,
                    text,
                    late: group.late,
                    title: group.names.join(", "),
                };
            });
    }

    get dueLevels() {
        return Math.max(1, ...this.dues.map((due) => due.level + 1));
    }

    makeCenters() {
        const { run, candidate } = this.props;
        return run.centers.map((center) => ({
            key: center.key,
            name: center.name,
            blocks: this.blocks(center),
            original: run.operations
                .filter((op) => op.center === center.key)
                .map((op) => this.bar(op, op, "original")),
            proposed: run.operations
                .filter((op) => candidate?.slots?.[op.key]?.center === center.key)
                .map((op) => this.bar(op, candidate.slots[op.key], "proposed")),
        }));
    }

    bar(op, slot, version) {
        const { at } = this.axis;
        const { candidate, selected } = this.props;
        const start = moment(slot.start);
        const end = moment(slot.end);
        const planned = candidate?.slots?.[op.key];
        const moved = Boolean(planned?.changed);
        const outcome = version === "proposed" && candidate.orders[op.order];
        const late = outcome && outcome.finish === slot.end ? outcome.late_minutes : 0;
        const name = `${op.order_name} ${op.name}`;
        const facts = [
            name,
            version === "original" ? _t("original slot") : _t("proposed slot"),
            this.centerName(slot.center),
            span(start, end),
        ];
        if (op.fixed) {
            facts.push(_t("fixed"));
        }
        if (moved) {
            facts.push(version === "original" ? _t("moves away") : _t("changed"));
        }
        if (late) {
            facts.push(_t("order %s min late", late));
        }
        return {
            key: op.key,
            version,
            name,
            slot,
            fixed: op.fixed,
            moved,
            late,
            label: facts.join(", "),
            selected: selected === op.key,
            style: `left:${at(start)}%;width:${at(end) - at(start)}%`,
        };
    }

    centerName(key) {
        return this.props.run.centers.find((center) => center.key === key)?.name || "";
    }

    /** Outage, bookings and closed time, clipped to the visible axis. */
    blocks(center) {
        const { from, to, at } = this.axis;
        const { outage } = this.props.run;
        const blocks = [];
        const add = (kind, start, end, label) => {
            const first = start < from ? from : start;
            const last = end > to ? to : end;
            if (last > first) {
                const left = at(first);
                blocks.push({
                    key: `${kind}-${+start}`,
                    kind,
                    label,
                    style: `left:${left}%;width:${at(last) - left}%`,
                });
            }
        };
        const stop = outage && outage.center === center.key && outage;
        let open = from;
        for (const window of center.windows) {
            add("closed", open, moment(window.start), _t("Closed"));
            const end = moment(window.end);
            open = end > open ? end : open;
        }
        add("closed", open, to, _t("Closed"));
        for (const row of center.blocked) {
            if (stop && row.start === stop.start && row.end === stop.end) {
                continue; // The same stop, already recorded as time off in Odoo.
            }
            const start = moment(row.start);
            const end = moment(row.end);
            const words = row.kind === "booked" ? _t("Booked") : _t("Time off");
            add(row.kind, start, end, `${words} ${span(start, end)}`);
        }
        if (stop) {
            const start = moment(stop.start);
            const end = moment(stop.end);
            add("outage", start, end, _t("Outage %s", span(start, end)));
        }
        return blocks;
    }
}
