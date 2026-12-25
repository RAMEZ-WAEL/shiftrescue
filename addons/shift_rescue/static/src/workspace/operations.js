import { Component, onWillRender, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { clock, moment, sameDay, span, stamp, whole } from "./times";

const LONG_LIST = 40; // Longer plans start with the changed operations only.

/** Every operation with its slots, the reason and the commitment to keep it. */
export class RescueOperations extends Component {
    static template = "shift_rescue.Operations";
    static props = {
        data: Object,
        candidate: { type: [Object, Boolean], optional: true },
        draft: Object,
        selected: { type: [String, Boolean], optional: true },
        busy: Boolean,
        whatIf: Boolean,
        onLock: Function,
        onOpen: Function,
    };

    setup() {
        this.draft = useState(this.props.draft);
        this.view = useState({ changedOnly: null }); // null follows the length of the list
        onWillRender(() => {
            this.all = this.makeRows();
            this.changed = this.all.filter((row) => row.changed);
            this.rows = this.filtered ? this.changed : [...this.changed, ...this.all.filter((row) => !row.changed)];
        });
    }

    get run() {
        return this.props.data.run;
    }

    get can() {
        return this.props.data.permissions;
    }

    get filtered() {
        return this.changed.length > 0 && (this.view.changedOnly ?? this.all.length > LONG_LIST);
    }

    get count() {
        return _t("%(shown)s of %(total)s operations", {
            shown: this.rows.length,
            total: this.all.length,
        });
    }

    get multiDay() {
        const { start, end } = this.props.data.scenario.horizon;
        const last = moment(end);
        return Boolean(start && end) && !sameDay(moment(start), last.minus({ minutes: 1 }));
    }

    makeRows() {
        const { data, candidate } = this.props;
        const { multiDay } = this;
        if (!this.run) {
            return data.lines.map((line) => ({
                key: `line-${line.id}`,
                line,
                name: line.name,
                workorderId: line.workorder_id,
                original: this.slotWords(line.center, line, true),
                due: stamp(moment(line.due)),
            }));
        }
        const lines = new Map(data.lines.map((line) => [line.workorder_id, line]));
        const centers = new Map(this.run.centers.map((center) => [center.key, center.name]));
        const { slots, orders } = candidate || {};
        const words = (slot) => this.slotWords(centers.get(slot.center), slot, multiDay);
        const fixed = { started: _t("Started"), locked: _t("Locked") };
        return this.run.operations.map((op) => {
            const slot = slots && slots[op.key];
            const outcome = orders && orders[op.order];
            return {
                key: op.key,
                line: lines.get(op.workorder_id),
                name: op.name,
                order: op.order_name,
                workorderId: op.workorder_id,
                productionId: op.production_id,
                started: op.fixed_reason === "started",
                fixed: op.fixed && (fixed[op.fixed_reason] || _t("Not selected")),
                original: words(op),
                proposed: slot && words(slot),
                changed: slot && slot.changed,
                due: multiDay ? stamp(moment(op.due)) : clock(moment(op.due)),
                late: outcome && outcome.late_minutes,
                lateText: outcome && this.lateWords(outcome.late_minutes),
                reason: slot && slot.reason,
                root: slot && slot.root,
            };
        });
    }

    /** The time never breaks over two lines. */
    slotWords(center, { start, end }, withDay) {
        const time = span(moment(start), moment(end), withDay).replaceAll(" ", "\u00a0");
        return time ? _t("%(center)s, %(time)s", { center: whole(center), time }) : center;
    }

    lateWords(minutes) {
        return minutes ? _t("%s min late", minutes) : _t("on time");
    }

    toggleChanged() {
        this.view.changedOnly = !this.filtered;
    }
}
