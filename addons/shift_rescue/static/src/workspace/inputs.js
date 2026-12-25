import { Component, useEffect, useRef, useState } from "@odoo/owl";
import { DateTimeInput } from "@web/core/datetime/datetime_input";
import { localization } from "@web/core/l10n/localization";
import { _t } from "@web/core/l10n/translation";
import { LARGEST_LIMIT } from "./draft";
import { plain, span } from "./times";

const SINGLE_STEPS = 12; // Above this the server compares evenly spaced limits.

/** The disruption and the assumptions of one comparison. */
export class RescueInputs extends Component {
    static template = "shift_rescue.Inputs";
    static components = { DateTimeInput };
    static props = {
        draft: Object,
        stations: Array,
        disabled: Boolean,
        compared: Boolean,
        error: String,
        onChange: Function,
        onCompare: Function,
    };

    setup() {
        this.draft = useState(this.props.draft);
        this.form = useRef("form");
        this.added = false;
        this.largest = LARGEST_LIMIT;
        useEffect(
            (key) => {
                if (key) {
                    this.form.el.querySelector(`[data-period="${key}"] select`)?.focus();
                    this.added = false;
                }
            },
            () => [this.added]
        );
    }

    get inputFormat() {
        return localization.dateTimeFormat.replace(":ss", "");
    }

    get step() {
        return this.draft.data.scenario.step;
    }

    get groups() {
        const { rows } = this.draft;
        return [
            { kind: "stop", title: _t("Also unavailable") },
            { kind: "extra", title: _t("What if this station worked extra time") },
        ]
            .map((group) => ({ ...group, rows: rows.filter((row) => row.kind === group.kind) }))
            .filter((group) => group.rows.length);
    }

    get stepped() {
        return this.draft.values.limit > SINGLE_STEPS;
    }

    get windowNote() {
        const { start, end } = this.draft.window;
        return _t("The planning window grows to %s, so that the extra time counts.", span(start, end, true));
    }

    /** The current station stays in the list while the others load. */
    choices(center, name) {
        const known = !center || this.props.stations.some((row) => row.id === center);
        return known ? this.props.stations : [{ id: center, name }, ...this.props.stations];
    }

    get outageName() {
        return this.draft.data.scenario.outage?.center;
    }

    edit(values) {
        this.draft.edit(values);
        this.props.onChange();
    }

    editRow(key, values) {
        this.draft.editRow(key, values);
        this.props.onChange();
    }

    add(kind) {
        this.added = this.draft.addRow(kind);
        this.props.onChange();
    }

    remove(key) {
        this.draft.removeRows((row) => row.key === key);
        this.props.onChange();
        this.form.el.querySelector("button[name=add_stop], button[name=add_extra]").focus();
    }

    undo() {
        this.draft.undo();
        this.props.onChange();
    }

    station(ev) {
        return Number(ev.target.value) || false;
    }

    limit(ev) {
        return ev.target.value === "" ? NaN : Number(ev.target.value);
    }

    get limitText() {
        const { limit } = this.draft.values;
        return Number.isNaN(limit) ? "" : String(limit);
    }

    plain(value) {
        return plain(value);
    }
}
