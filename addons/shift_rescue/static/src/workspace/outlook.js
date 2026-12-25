import { Component, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { duration, moment, stamp } from "./times";

const SHORT_LIST = 8;

/** Who is late or close to it, and which stations carry the plan. */
export class RescueOutlook extends Component {
    static template = "shift_rescue.Outlook";
    static props = { run: Object, candidate: Object };

    setup() {
        this.view = useState({ all: false });
    }

    // -- orders --------------------------------------------------------------------
    get orders() {
        const { run, candidate } = this.props;
        const labels = { late: _t("Late"), tight: _t("Tight"), safe: _t("On time") };
        return run.orders
            .map((order) => ({ ...order, ...candidate.orders[order.key] }))
            .sort((a, b) => a.slack - b.slack)
            .map((order) => ({
                key: order.key,
                name: order.name,
                product: order.product,
                risk: order.risk,
                label: labels[order.risk],
                margin: order.late_minutes
                    ? _t("%s late", duration(order.late_minutes))
                    : order.slack
                      ? _t("%s to spare", duration(order.slack))
                      : _t("no time to spare"),
                title: _t("Due %(due)s, planned finish %(finish)s", {
                    due: stamp(moment(order.due)),
                    finish: stamp(moment(order.finish)),
                }),
            }));
    }

    get shownOrders() {
        return this.view.all ? this.orders : this.orders.slice(0, SHORT_LIST);
    }

    get hasMore() {
        return this.props.run.orders.length > SHORT_LIST;
    }

    get hasTight() {
        return Object.values(this.props.candidate.orders).some((order) => order.risk === "tight");
    }

    get orderSummary() {
        const count = { late: 0, tight: 0, safe: 0 };
        Object.values(this.props.candidate.orders).forEach((order) => count[order.risk]++);
        return _t("%(late)s late, %(tight)s tight, %(safe)s with time to spare", count);
    }

    // -- stations --------------------------------------------------------------------
    get stations() {
        const { run, candidate } = this.props;
        return run.centers
            .filter((center) => run.stations[center.key] || candidate.stations[center.key])
            .map((center) => {
                const before = run.stations[center.key];
                const after = candidate.stations[center.key];
                const lost = (after || before).lost;
                return {
                    key: center.key,
                    name: center.name,
                    lost: lost ? _t("%s not available", duration(lost)) : "",
                    before: this.load(before),
                    after: this.load(after),
                    held: candidate.bottleneck?.center === center.key,
                };
            });
    }

    load(row) {
        if (!row || row.percent === null) {
            return { share: 0, percent: "", detail: _t("No working time") };
        }
        return {
            share: Math.min(100, row.percent),
            over: row.percent > 100,
            percent: _t("%s%", row.percent),
            detail: _t("%(busy)s of %(available)s", {
                busy: duration(row.busy),
                available: duration(row.available),
            }),
        };
    }
}
