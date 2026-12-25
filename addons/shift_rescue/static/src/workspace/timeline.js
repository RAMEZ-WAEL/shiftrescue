import { Component, onMounted, onWillRender, useExternalListener, useRef, useState } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { localization } from "@web/core/l10n/localization";
import { _t } from "@web/core/l10n/translation";
import { MINUTE, clock, day, fromMillis, moment, sameDay, span, whole } from "./times";

const TICKS = [15, 30, 60, 120, 240, 480];
const TICK_PX = 100; // Room for one time label.
const BAR_PX = [27, 72]; // The shortest bar: a click target, or room for a name.
const ROOMY_PX = 1200; // Bars get room for their names while the axis stays below this.
const ZOOMS = [1, 1.5, 2, 3, 4, 6];
const NIGHT = 30 * MINUTE; // Hours between two working days shrink to this.
const LABEL_PX = 136; // The station names and the margins beside the track.
const LETTER_PX = 7; // Generous label width, used to stack due times that are close.
const MANY_DUES = 8;

const add = (list, start, end) => list.push([+moment(start), +moment(end)]);
const first = (ranges) => Math.min(...ranges.map((range) => range[0]));
const last = (ranges) => Math.max(...ranges.map((range) => range[1]));

/**
 * Original and proposed slots per work center, drawn from server times only.
 *
 * The time axis follows the reading direction on purpose: in Arabic it runs from
 * right to left, like the calendar and every other mirrored view in Odoo. All
 * positions are logical (inset-inline-start), so nothing here depends on it
 * except the arrow keys.
 */
export class RescueTimeline extends Component {
    static template = "shift_rescue.Timeline";
    static props = {
        run: Object,
        candidate: { type: [Object, Boolean], optional: true },
        selected: { type: [String, Boolean], optional: true },
        onSelect: Function,
    };

    setup() {
        this.root = useRef("root");
        this.view = useState({ day: false, zoom: 0, original: true, space: ROOMY_PX });
        this.current = false; // The one bar that Tab reaches: {key, version}
        const measure = () => {
            this.view.space = Math.max(0, this.root.el.clientWidth - LABEL_PX);
        };
        onMounted(measure);
        useExternalListener(window, "resize", measure);
        onWillRender(() => {
            if (this.run !== this.props.run) {
                this.run = this.props.run;
                this.readRun();
            }
            this.axis = this.makeAxis();
            this.ticks = this.makeTicks();
            this.dues = this.makeDues();
            this.centers = this.makeCenters();
            this.keepCurrent();
        });
    }

    // -- days --------------------------------------------------------------------

    /** Every period on the page, over all options, so that bars keep their place. */
    readRun() {
        const { run } = this;
        this.busy = [];
        run.operations.forEach((op) => add(this.busy, op.start, op.end));
        for (const option of run.candidates) {
            for (const slot of Object.values(option.slots || {})) {
                add(this.busy, slot.start, slot.end);
            }
        }
        [...run.stops, ...run.extra].forEach((row) => add(this.busy, row.start, row.end));
        this.open = [];
        for (const center of run.centers) {
            center.windows.forEach((row) => add(this.open, row.start, row.end));
        }
        const starts = new Map();
        for (const [start, end] of this.busy) {
            for (let at = fromMillis(start).startOf("day"); +at < end; at = at.plus({ days: 1 })) {
                starts.set(+at, at);
            }
        }
        this.days = [...starts.values()].sort((a, b) => a - b);
        this.names = new Map(run.centers.map((center) => [center.key, center.name]));
        this.view.day = this.days.length > 1 ? this.dayOfInterest() : false;
        this.view.zoom = 0;
    }

    /** Start where the trouble starts. */
    dayOfInterest() {
        const at = +moment(this.run.stops[0]?.start || this.run.operations[0].start);
        return +(this.days.findLast((row) => +row <= at) || this.days[0]);
    }

    get dayChoices() {
        return this.days.map((value) => ({ value: +value, label: day(value) }));
    }

    get dayIndex() {
        return this.days.findIndex((value) => +value === this.view.day);
    }

    showDay(value) {
        this.view.day = value;
        this.current = false;
        if (this.root.el) {
            this.root.el.scrollLeft = 0;
        }
    }

    onDay(ev) {
        this.showDay(Number(ev.target.value) || false);
    }

    moveDay(step) {
        const next = this.days[this.dayIndex + step];
        if (next) {
            this.showDay(+next);
        }
    }

    zoom(step) {
        this.view.zoom = Math.min(ZOOMS.length - 1, Math.max(0, this.view.zoom + step));
    }

    get canZoomIn() {
        return this.view.zoom < ZOOMS.length - 1;
    }

    // -- axis --------------------------------------------------------------------

    /** One stretch of time for each day in view. The nights between them shrink. */
    makeAxis() {
        const { run, view } = this;
        const several = this.days.length > 1;
        const days = view.day ? this.days.filter((value) => +value === view.day) : this.days;
        const pieces = [];
        for (const start of several ? days : [this.days[0]]) {
            const [from, to] = several
                ? [+start, +start.plus({ days: 1 })]
                : [-Infinity, Infinity];
            const inside = [...this.busy, ...(several ? this.open : [])]
                .filter(([begin, end]) => begin < to && end > from)
                .map(([begin, end]) => [Math.max(begin, from), Math.min(end, to)]);
            if (!several) {
                for (const { due } of run.orders) {
                    // An overdue order would stretch the picture back to its promised day.
                    if (due >= run.horizon.start && due <= run.horizon.end) {
                        add(inside, due, due);
                    }
                }
            }
            const begin = +fromMillis(first(inside)).startOf("hour");
            const hour = 60 * MINUTE;
            pieces.push({
                from: begin,
                to: begin + Math.ceil((last(inside) - begin) / hour) * hour,
            });
        }
        let total = -NIGHT;
        for (const piece of pieces) {
            piece.offset = total + NIGHT;
            total = piece.offset + piece.to - piece.from;
        }
        const at = (value) => {
            const piece = pieces.findLast((row) => row.from <= value) || pieces[0];
            const inside = Math.min(Math.max(value, piece.from), piece.to) - piece.from;
            return (100 * (piece.offset + inside)) / total;
        };
        const shortest = Math.min(
            ...run.operations.map((op) => moment(op.end) - moment(op.start))
        );
        const [small, large] = BAR_PX;
        const bar = Math.min(large, Math.max(small, (ROOMY_PX * shortest) / total));
        const width = Math.round((total / shortest) * bar * ZOOMS[view.zoom]);
        const shows = (start, end) => pieces.some((row) => start < row.to && end > row.from);
        // The track fills the page, so a bar can be wider than it has to be.
        const drawn = Math.max(width, view.space);
        return { pieces, at, width, drawn, shows, tight: bar < large };
    }

    makeTicks() {
        const { pieces, at, drawn } = this.axis;
        const minutes = pieces.reduce((sum, row) => sum + (row.to - row.from) / MINUTE, 0);
        const room = drawn / TICK_PX;
        const step = TICKS.find((size) => minutes / size <= room) || TICKS.at(-1);
        const ticks = [];
        for (const { from, to } of pieces) {
            let previous = false;
            for (let value = from; value < to; value += step * MINUTE) {
                const time = fromMillis(value);
                const newDay = previous ? !sameDay(previous, time) : pieces.length > 1;
                ticks.push({
                    key: value,
                    left: at(value),
                    label: newDay ? day(time) : clock(time),
                    newDay,
                });
                previous = time;
            }
        }
        return ticks;
    }

    // -- promised times ------------------------------------------------------------
    makeDues() {
        const { at, drawn, shows } = this.axis;
        const { candidate } = this.props;
        const orders = this.run.orders.filter((row) => {
            const due = +moment(row.due);
            return row.due <= this.run.horizon.end && shows(due - 1, due + 1);
        });
        const single = new Set(orders.map((row) => row.due)).size <= MANY_DUES;
        const groups = new Map();
        for (const order of orders) {
            // Many promises: one label for each stretch between two time labels.
            const due = +moment(order.due);
            const key = single ? order.due : this.ticks.findLast((row) => row.key <= due)?.key;
            const group = groups.get(key) || { key, due: order.due, names: [], late: 0, count: 0 };
            const late = candidate?.orders?.[order.key]?.late_minutes || 0;
            group.names.push(order.name);
            group.late = Math.max(group.late, late);
            group.count += late ? 1 : 0;
            group.due = group.due < order.due ? group.due : order.due;
            groups.set(key, group);
        }
        const levels = [];
        return [...groups.values()]
            .sort((a, b) => (a.due < b.due ? -1 : 1))
            .map((group) => {
                const text = single ? this.dueText(group) : this.duesText(group);
                // Labels near the far edge are written on the other side of their line.
                const left = at(+moment(group.due));
                const share = (100 * (text.length * LETTER_PX + 12)) / Math.max(drawn, 700);
                const flip = left + share > 100;
                const [start, end] = flip ? [left - share, left] : [left, left + share];
                let level = levels.findIndex((taken) =>
                    taken.every((range) => end <= range[0] || start >= range[1])
                );
                if (level < 0) {
                    level = levels.push([]) - 1;
                }
                levels[level].push([start, end]);
                return {
                    key: group.key,
                    left,
                    flip,
                    text,
                    style: `inset-inline-${flip ? "end" : "start"}:${flip ? 100 - left : left}%;--sr-level:${level}`,
                    level,
                    late: group.late,
                    exact: single,
                    title: group.names.join(", "),
                };
            });
    }

    /** Lines at exact times. With many orders only the selected one gets a line. */
    get dueLines() {
        const { candidate, selected } = this.props;
        const exact = this.dues.filter((due) => due.exact);
        if (exact.length || !selected) {
            return exact;
        }
        const op = this.run.operations.find((row) => row.key === selected);
        const due = +moment(op.due);
        const late = candidate?.orders?.[op.order]?.late_minutes;
        return this.axis.shows(due - 1, due + 1) ? [{ key: due, left: this.axis.at(due), late }] : [];
    }

    dueText({ due, names, late }) {
        const values = {
            orders: names.length > 2 ? _t("%s orders", names.length) : names.map(whole).join(", "),
            time: clock(moment(due)),
            late,
        };
        return late
            ? _t("%(orders)s due %(time)s, %(late)s min late", values)
            : _t("%(orders)s due %(time)s", values);
    }

    duesText({ names, count }) {
        const values = { due: names.length, late: count };
        return count ? _t("%(due)s due, %(late)s late", values) : _t("%s due", names.length);
    }

    get dueLevels() {
        return Math.max(1, ...this.dues.map((due) => due.level + 1));
    }

    // -- lanes ---------------------------------------------------------------------
    makeCenters() {
        const { slots } = this.props.candidate || {};
        const lanes = new Map(
            this.run.centers.map((center) => [center.key, { original: [], proposed: [] }])
        );
        const place = (op, slot, version) => {
            if (this.axis.shows(+moment(slot.start), +moment(slot.end))) {
                lanes.get(slot.center)?.[version].push(this.bar(op, slot, version));
            }
        };
        for (const op of this.run.operations) {
            place(op, op, "original");
            if (slots?.[op.key]) {
                place(op, slots[op.key], "proposed");
            }
        }
        const byTime = (a, b) => a.start - b.start;
        return this.run.centers.map((center) => {
            const { original, proposed } = lanes.get(center.key);
            return {
                key: center.key,
                name: center.name,
                blocks: this.blocks(center),
                lanes: [
                    ...(this.view.original
                        ? [{ version: "original", bars: original.sort(byTime) }]
                        : []),
                    { version: "proposed", bars: proposed.sort(byTime) },
                ],
            };
        });
    }

    bar(op, slot, version) {
        const { at, drawn } = this.axis;
        const { candidate, selected } = this.props;
        const start = moment(slot.start);
        const end = moment(slot.end);
        const moved = Boolean(candidate?.slots?.[op.key]?.changed);
        const outcome = version === "proposed" && candidate.orders[op.order];
        const late = outcome && outcome.finish === slot.end ? outcome.late_minutes : 0;
        const name = `${op.order_name} ${op.name}`;
        const facts = [
            name,
            version === "original" ? _t("original slot") : _t("proposed slot"),
            this.names.get(slot.center) || "",
            span(start, end, this.days.length > 1),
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
        const left = at(+start);
        const share = at(+end) - left;
        const room = (share * drawn) / 100 - 14;
        const text = [name, op.order_name].find((words) => words.length * LETTER_PX <= room);
        const short = !text && op.order_name.length * LETTER_PX <= room + 12;
        return {
            key: op.key,
            version,
            slot,
            start: +start,
            fixed: op.fixed,
            moved,
            late,
            text: text || (short ? op.order_name : ""),
            short,
            label: facts.join(", "),
            selected: selected === op.key,
            style: `inset-inline-start:${left}%;width:${share}%`,
        };
    }

    /** Stops, extra time, bookings and closed hours, clipped to the visible axis. */
    blocks(center) {
        const { at, pieces, shows } = this.axis;
        const blocks = [];
        const put = (kind, start, end, label) => {
            for (const [index, piece] of pieces.entries()) {
                const from = Math.max(+start, piece.from);
                const to = Math.min(+end, piece.to);
                if (to > from) {
                    const left = at(from);
                    blocks.push({
                        key: `${kind}-${+start}-${index}`,
                        kind,
                        label,
                        style: `inset-inline-start:${left}%;width:${at(to) - left}%`,
                    });
                }
            }
        };
        const mine = (rows) => rows.filter((row) => row.center === center.key);
        const stops = mine(this.run.stops);
        let open = pieces[0].from;
        for (const window of center.windows) {
            put("closed", open, +moment(window.start), _t("Closed"));
            open = Math.max(open, +moment(window.end));
        }
        put("closed", open, pieces.at(-1).to, _t("Closed"));
        for (const row of mine(this.run.extra)) {
            const [start, end] = [moment(row.start), moment(row.end)];
            put("extra", start, end, _t("What if: extra time %s", span(start, end)));
        }
        const words = {
            booked: _t("Booked"),
            started: _t("Started work"),
            off: _t("Time off"),
        };
        for (const row of center.blocked) {
            const same = (stop) => row.start === stop.start && row.end === stop.end;
            if (stops.some(same)) {
                continue; // The same stop, already recorded as time off in Odoo.
            }
            const [start, end] = [moment(row.start), moment(row.end)];
            if (shows(+start, +end)) {
                put(row.kind, start, end, `${words[row.kind] || words.off} ${span(start, end)}`);
            }
        }
        for (const stop of stops) {
            const [start, end] = [moment(stop.start), moment(stop.end)];
            put("outage", start, end, _t("Outage %s", span(start, end)));
        }
        return blocks;
    }

    // -- keyboard --------------------------------------------------------------------

    /** Tab reaches one bar. The arrow keys move from there. */
    keepCurrent() {
        const bars = this.centers.flatMap((center) => center.lanes.flatMap((lane) => lane.bars));
        const is = (row) => (bar) => bar.key === row.key && bar.version === row.version;
        const bar =
            (this.current && bars.find(is(this.current))) ||
            bars.findLast((row) => row.selected) ||
            bars[0];
        this.current = bar ? { key: bar.key, version: bar.version } : false;
    }

    isCurrent(bar) {
        return bar.key === this.current.key && bar.version === this.current.version;
    }

    onKeydown(ev) {
        const button = ev.target.closest(".o_sr_bar");
        const ahead = localization.direction === "rtl" ? -1 : 1; // Time runs with the script.
        const steps = { ArrowRight: ahead, ArrowLeft: -ahead, Home: -Infinity, End: Infinity };
        const lanes = this.centers.flatMap((center) => center.lanes).filter((row) => row.bars.length);
        if (!button || !(ev.key in steps || ["ArrowUp", "ArrowDown"].includes(ev.key))) {
            return;
        }
        ev.preventDefault();
        const { op, version } = button.dataset;
        const find = (lane) =>
            lane.version === version ? lane.bars.findIndex((bar) => bar.key === op) : -1;
        const row = lanes.findIndex((lane) => find(lane) >= 0);
        if (row < 0) {
            return;
        }
        const index = find(lanes[row]);
        let next;
        if (ev.key in steps) {
            const { bars } = lanes[row];
            next = bars[Math.min(bars.length - 1, Math.max(0, index + steps[ev.key]))];
        } else {
            const { start } = lanes[row].bars[index];
            const other = lanes[row + (ev.key === "ArrowDown" ? 1 : -1)];
            next = other?.bars.reduce((best, bar) =>
                Math.abs(bar.start - start) < Math.abs(best.start - start) ? bar : best
            );
        }
        if (next) {
            this.focusBar(next);
        }
    }

    focusBar(bar) {
        const target = this.root.el.querySelector(
            `.o_sr_bar[data-op="${bar.key}"][data-version="${bar.version}"]`
        );
        target.focus({ preventScroll: true });
        const calm = browser.matchMedia("(prefers-reduced-motion: reduce)").matches;
        target.scrollIntoView({
            block: "nearest",
            inline: "nearest",
            behavior: calm ? "instant" : "smooth",
        });
    }

    /** Moves the tab stop by hand, because drawing every bar again would be slow. */
    onFocusin(ev) {
        const button = ev.target.closest(".o_sr_bar");
        if (button) {
            this.root.el
                .querySelectorAll(".o_sr_bar[tabindex='0']")
                .forEach((bar) => bar.setAttribute("tabindex", "-1"));
            button.setAttribute("tabindex", "0");
            this.current = { key: button.dataset.op, version: button.dataset.version };
        }
    }

    // -- legend ----------------------------------------------------------------------

    /** Only what is on screen. */
    get legend() {
        const kinds = new Set(this.centers.flatMap((c) => c.blocks.map((block) => block.kind)));
        const bars = this.centers.flatMap((c) => c.lanes.flatMap((lane) => lane.bars));
        return {
            outage: kinds.has("outage"),
            extra: kinds.has("extra"),
            fixed: bars.some((bar) => bar.fixed),
            late: bars.some((bar) => bar.late),
        };
    }
}
