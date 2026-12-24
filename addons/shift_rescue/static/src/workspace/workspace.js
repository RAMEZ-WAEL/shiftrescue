import { Component, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { DateTimeInput } from "@web/core/datetime/datetime_input";
import { serializeDateTime } from "@web/core/l10n/dates";
import { localization } from "@web/core/l10n/localization";
import { _t } from "@web/core/l10n/translation";
import { ConnectionLostError } from "@web/core/network/rpc";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { Layout } from "@web/search/layout";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { RescueTimeline } from "./timeline";
import { clock, moment, sameDay, span, stamp } from "./times";

const MODEL = "shift.rescue.scenario";
const POLL_MS = 1000;
const LARGEST_LIMIT = 12;

/** Compare recovery plans, then propose, review and apply one of them. */
export class RescueWorkspace extends Component {
    static template = "shift_rescue.Workspace";
    static components = { DateTimeInput, Layout, RescueTimeline };
    static props = { ...standardActionServiceProps };
    static displayName = _t("Recovery comparison");

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.title = useRef("title");
        this.note = useRef("note");
        const { action, state: restored } = this.props;
        this.scenarioId =
            action.params?.scenario_id || action.context?.active_id || restored?.scenarioId;
        this.state = useState({
            phase: this.scenarioId ? "loading" : "empty",
            loadError: "",
            data: null,
            choice: restored?.choice || false, // {runId, key}, false follows the default
            operation: false,
            edits: {},
            locks: {},
            reason: null,
            rejecting: false,
            rejection: "",
            busy: false,
            error: false, // {at, text}
            live: "",
            offline: false,
        });
        this.stations = useState([]);
        this.sent = 0; // number of the newest request
        this.shown = 0; // responses up to this number are out of date
        this.polls = 0;
        this.alive = true;
        this.editor = false;
        useSetupAction({
            getLocalState: () => ({ scenarioId: this.scenarioId, choice: this.state.choice }),
        });
        onWillStart(async () => {
            if (this.scenarioId) {
                await this.load();
            }
        });
        onWillUnmount(() => {
            this.alive = false;
            clearTimeout(this.timer);
        });
    }

    // -- loading ---------------------------------------------------------------

    /** Show a response only if nothing newer was shown or requested by a click. */
    async load({ background = false } = {}) {
        const number = ++this.sent;
        const orm = background ? this.orm.silent : this.orm;
        let data;
        try {
            data = await orm.call(MODEL, "get_workspace", [[this.scenarioId]]);
        } catch (error) {
            if (this.alive && number > this.shown) {
                this.loadFailed(error);
            }
            return;
        }
        const known = this.state.data?.run?.id || 0;
        if (!this.alive || number <= this.shown || (data.run && data.run.id < known)) {
            return;
        }
        this.shown = number;
        this.receive(data);
    }

    receive(data) {
        const wasSearching = this.searching;
        this.state.offline = false;
        this.state.data = data;
        this.state.phase = "ready";
        if (this.state.choice && this.state.choice.runId !== data.run?.id) {
            this.state.choice = false;
        }
        this.env.config.setDisplayName(_t("%s comparison", data.scenario.name));
        if (this.can.edit && !this.editor) {
            this.editor = true;
            this.loadStations();
        }
        if (wasSearching && !this.searching) {
            this.state.live = this.compared
                ? _t("Comparison finished. %s", this.headline)
                : _t("The search ended without a comparison.");
        }
        clearTimeout(this.timer);
        if (this.searching) {
            this.timer = setTimeout(() => this.poll(), POLL_MS);
        }
    }

    /** Keep asking even when one answer is slow, with at most three in flight. */
    async poll() {
        clearTimeout(this.timer);
        if (!this.alive || !this.searching) {
            return;
        }
        this.timer = setTimeout(() => this.poll(), POLL_MS);
        if (this.polls < 3) {
            this.polls++;
            try {
                await this.load({ background: true });
            } finally {
                this.polls--;
            }
        }
    }

    loadFailed(error) {
        if (this.state.data) {
            if (error instanceof ConnectionLostError) {
                this.state.offline = true;
            } else {
                this.state.error = { at: "page", text: this.words(error) };
            }
            return;
        }
        const denied = error.exceptionName === "odoo.exceptions.AccessError";
        this.state.phase = denied ? "denied" : "error";
        this.state.loadError = this.words(error);
    }

    async loadStations() {
        try {
            const rows = await this.orm.searchRead("mrp.workcenter", [], ["name"], { limit: 200 });
            this.stations.push(...rows);
        } catch {
            // The current station stays available, so the page remains usable.
        }
    }

    words(error) {
        if (error instanceof ConnectionLostError) {
            return _t("The connection was lost. Check it and try again.");
        }
        return (
            error.data?.message || _t("Something went wrong. Nothing was changed. Try again.")
        );
    }

    async refresh() {
        this.state.error = false;
        await this.load();
        if (!this.state.error) {
            this.state.live = _t("Refreshed.");
        }
    }

    // -- data on screen ----------------------------------------------------------
    get can() {
        return this.state.data?.permissions || {};
    }

    get scenario() {
        return this.state.data.scenario;
    }

    get run() {
        return this.state.data?.run || false;
    }

    get searching() {
        return ["queued", "running"].includes(this.run && this.run.status);
    }

    get compared() {
        return Boolean(this.run && this.run.status === "done" && this.run.candidates.length);
    }

    get options() {
        return this.compared ? this.run.candidates.filter((row) => row.kind === "search") : [];
    }

    get baseline() {
        return this.compared && this.run.candidates.find((row) => row.kind === "baseline");
    }

    /** The smallest limit that reaches the best result found. */
    get bestOption() {
        return this.options
            .filter((row) => row.slots)
            .reduce(
                (best, row) =>
                    !best ||
                    row.late_orders < best.late_orders ||
                    (row.late_orders === best.late_orders && row.late_minutes < best.late_minutes)
                        ? row
                        : best,
                false
            );
    }

    get proposedId() {
        return this.state.data?.selected_candidate_id;
    }

    get candidate() {
        if (!this.compared) {
            return false;
        }
        const chosen = this.state.choice && this.state.choice.id;
        const find = (id) => this.run.candidates.find((row) => row.id === id);
        return find(chosen) || find(this.proposedId) || this.bestOption || this.options.at(-1);
    }

    /** Reviewers decide on the proposed plan only, so it must be the one shown. */
    get showsProposal() {
        return this.candidate && this.candidate.id === this.proposedId;
    }

    // -- wording -----------------------------------------------------------------
    get outageSentence() {
        const { outage } = this.scenario;
        if (!outage) {
            return _t("No outage is set. The current schedule is compared as it is.");
        }
        const start = moment(outage.start);
        return _t("%(center)s is unavailable, %(period)s.", {
            center: outage.center,
            period: span(start, moment(outage.end), true),
        });
    }

    /** Answers the planner's question and says when the answer is not proven. */
    get headline() {
        const total = this.run.orders.length;
        const solution = this.options.find((row) => row.slots && !row.late_orders);
        if (solution) {
            const moves = solution.changes;
            const fewer = this.options.filter((row) => row.limit < moves);
            const proven = fewer.every((row) => ["optimal", "infeasible"].includes(row.status));
            if (!moves) {
                return _t("No operation has to move. All orders are on time.");
            }
            if (!proven) {
                return _t(
                    "Moving %s operations keeps all orders on time. Fewer moves were not ruled out.",
                    moves
                );
            }
            return moves === 1
                ? _t("1 operation has to move to keep all orders on time.")
                : _t("%(moves)s operations have to move to keep all %(total)s orders on time.", {
                      moves,
                      total,
                  });
        }
        const best = this.bestOption;
        const limit = this.options.at(-1)?.limit;
        if (!best) {
            return this.options.every((row) => row.status === "infeasible")
                ? _t("No working plan exists with up to %s changes.", limit)
                : _t("No working plan was found with up to %s changes.", limit);
        }
        const values = {
            limit,
            late: this.lateWords(best),
        };
        return best.status === "optimal" && this.options.at(-1).status === "optimal"
            ? _t("Up to %(limit)s changes cannot keep all orders on time: %(late)s.", values)
            : _t("No on-time plan was found with up to %(limit)s changes: %(late)s.", values);
    }

    lateWords(option) {
        if (!option.late_orders) {
            return _t("all orders on time");
        }
        return option.late_orders === 1
            ? _t("1 order late by %s min", option.late_minutes)
            : _t("%(orders)s orders late, %(minutes)s min in total", {
                  orders: option.late_orders,
                  minutes: option.late_minutes,
              });
    }

    optionTitle(option) {
        if (option.kind === "baseline") {
            return _t("Delay in place");
        }
        return option.limit === 1 ? _t("1 change") : _t("%s changes", option.limit);
    }

    optionResult(option) {
        if (option.slots) {
            return _t("%(orders)s late, %(minutes)s min", {
                orders: option.late_orders,
                minutes: option.late_minutes,
            });
        }
        if (option.kind === "baseline") {
            return _t("Does not fit");
        }
        return option.status === "infeasible" ? _t("No plan exists") : _t("No answer found");
    }

    /** Text for a chosen option that has no plan. */
    get gap() {
        const option = this.candidate;
        if (!option || option.slots) {
            return "";
        }
        if (option.kind === "baseline") {
            return _t("Delaying work in place does not fit in this window.");
        }
        if (option.status === "infeasible") {
            return option.limit === 0
                ? _t("The current schedule does not work with this outage, so something has to move.")
                : _t("No working plan exists within this limit. This is proven for this window.");
        }
        return _t(
            "The search stopped at its limit without an answer. A plan may still exist. " +
                "Raise the search limit in the scenario details, or select fewer work orders."
        );
    }

    get tradeoff() {
        const option = this.candidate;
        if (option.kind === "baseline") {
            return _t("Choose a change limit to compare a planned recovery.");
        }
        if (option.next) {
            return option.next.text;
        }
        return option.slots && !option.late_orders
            ? _t("None needed. All orders are on time.")
            : _t("A larger limit in this comparison does not help.");
    }

    get searchNote() {
        const { run, candidate } = this;
        const parts = [candidate.status_label];
        if (candidate.kind === "baseline") {
            parts[0] = _t("Fixed policy, not a search");
        } else {
            parts.push(
                _t("%(nodes)s search nodes in %(ms)s ms", {
                    nodes: candidate.nodes.toLocaleString(),
                    ms: Math.round(candidate.elapsed_ms),
                })
            );
        }
        parts.push(
            _t("window %(period)s, %(step)s-minute grid", {
                period: span(moment(run.horizon.start), moment(run.horizon.end)),
                step: run.step,
            }),
            _t("input version %(version)s from %(time)s", {
                version: run.input_version,
                time: stamp(moment(run.captured_at)),
            })
        );
        return parts.join(", ") + ".";
    }

    /** Same rule as every other Odoo view: times follow the browser's timezone. */
    get zoneNote() {
        const zone = moment(this.run.horizon.start).zoneName;
        const plant = this.run.tz;
        return plant === zone
            ? _t("Times are in %s.", zone)
            : _t("Times are in %(zone)s. The plant works in %(plant)s.", { zone, plant });
    }

    get stateClass() {
        const tones = { applied: "good", stale: "warn", failed: "warn", rejected: "warn" };
        return `o_sr_state_${tones[this.scenario.state] || "plain"}`;
    }

    /** Who acts next, for users who cannot act themselves. */
    get waiting() {
        const { state, submitted_by, submitted_at, approved_by, approved_at } = this.scenario;
        const proposed = _t("Proposed by %(name)s, %(time)s.", {
            name: submitted_by,
            time: stamp(moment(submitted_at)),
        });
        if (this.can.own_proposal && ["submitted", "approved"].includes(state)) {
            return _t("You prepared this plan, so another supervisor has to decide.");
        }
        if (state === "submitted") {
            return this.can.approve ? proposed : `${proposed} ${_t("A supervisor decides next.")}`;
        }
        if (state === "approved") {
            const approved = _t("Approved by %(name)s, %(time)s.", {
                name: approved_by,
                time: stamp(moment(approved_at)),
            });
            return this.can.apply
                ? `${approved} ${_t("Odoo is not changed until you apply it.")}`
                : `${approved} ${_t("A supervisor applies it next.")}`;
        }
        return "";
    }

    get notice() {
        const { state, decision_note, applied_by, applied_at } = this.scenario;
        if (state === "applied") {
            const moved = this.state.data.result.operations.filter((row) => row.moved).length;
            return {
                kind: "success",
                title:
                    moved === 1
                        ? _t("Applied. 1 operation has a new slot in Odoo.")
                        : _t("Applied. %s operations have new slots in Odoo.", moved),
                text: _t("By %(name)s, %(time)s. Quantities and reservations are unchanged.", {
                    name: applied_by,
                    time: stamp(moment(applied_at)),
                }),
            };
        }
        if (state === "stale") {
            const { changes } = this.scenario;
            return {
                kind: "warning",
                title: _t("Not applied. The schedule changed after this plan was made."),
                text: changes.length ? "" : decision_note,
                changes,
                after: _t("Nothing was changed in Odoo."),
            };
        }
        if (state === "failed") {
            return {
                kind: "danger",
                title: _t("Not applied. Odoo could not store the plan."),
                text: decision_note,
                after: _t("Nothing was changed in Odoo."),
            };
        }
        if (state === "rejected") {
            return { kind: "warning", title: _t("Rejected."), text: decision_note };
        }
        if (this.run && this.run.error) {
            return {
                kind: "warning",
                title: this.compared ? _t("This comparison is incomplete.") : _t("No comparison."),
                text: this.run.error,
            };
        }
        return false;
    }

    // -- table -------------------------------------------------------------------
    get multiDay() {
        const { start, end } = this.scenario.horizon;
        const last = moment(end);
        return Boolean(start && end) && !sameDay(moment(start), last.minus({ minutes: 1 }));
    }

    get rows() {
        const lines = new Map(this.state.data.lines.map((line) => [line.workorder_id, line]));
        if (!this.run) {
            return this.state.data.lines.map((line) => ({
                key: `line-${line.id}`,
                line,
                name: line.name,
                workorderId: line.workorder_id,
                original: this.slotWords(line.center, line.start, line.end),
                due: stamp(moment(line.due)),
            }));
        }
        const centers = new Map(this.run.centers.map((center) => [center.key, center.name]));
        const { slots, orders } = this.candidate || {};
        const fixedWords = { started: _t("Started"), locked: _t("Locked") };
        const rows = this.run.operations.map((op) => {
            const slot = slots && slots[op.key];
            const outcome = orders && orders[op.order];
            return {
                key: op.key,
                line: lines.get(op.workorder_id),
                name: op.name,
                order: op.order_name,
                workorderId: op.workorder_id,
                productionId: op.production_id,
                fixed: op.fixed && (fixedWords[op.fixed_reason] || _t("Not selected")),
                original: this.slotWords(centers.get(op.center), op.start, op.end),
                proposed: slot && this.slotWords(centers.get(slot.center), slot.start, slot.end),
                changed: slot && slot.changed,
                due: this.multiDay ? stamp(moment(op.due)) : clock(moment(op.due)),
                late: outcome && outcome.late_minutes,
                judged: Boolean(outcome),
                reason: slot && slot.reason,
            };
        });
        return [...rows.filter((row) => row.changed), ...rows.filter((row) => !row.changed)];
    }

    slotWords(center, start, end) {
        return { center, time: span(moment(start), moment(end), this.multiDay || !this.run) };
    }

    get chosenRow() {
        return this.rows.find((row) => row.key === this.state.operation);
    }

    // -- inputs ------------------------------------------------------------------
    get inputs() {
        const { outage, max_changes } = this.scenario;
        return {
            center: outage ? outage.center_id : false,
            start: outage ? moment(outage.start) : false,
            end: outage ? moment(outage.end) : false,
            limit: max_changes,
            ...this.state.edits,
        };
    }

    /** Inputs stay in place, disabled, while this planner's search runs. */
    get showsInputs() {
        return this.can.edit || (this.editor && this.searching);
    }

    get limits() {
        return [...Array(LARGEST_LIMIT + 1).keys()];
    }

    get inputFormat() {
        return localization.dateTimeFormat.replace(":ss", "");
    }

    get stationChoices() {
        const { outage } = this.scenario;
        const known = this.stations.some((row) => outage && row.id === outage.center_id);
        return outage && !known
            ? [{ id: outage.center_id, name: outage.center }, ...this.stations]
            : this.stations;
    }

    isLocked(line) {
        return this.state.locks[line.id] ?? line.locked;
    }

    /** Only the inputs that differ from the saved scenario. */
    get changedInputs() {
        const { outage, max_changes } = this.scenario;
        const { center, start, end, limit } = this.inputs;
        const vals = {};
        const text = (value) => (value ? serializeDateTime(value) : false);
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
        const commands = this.state.data.lines
            .filter((line) => this.isLocked(line) !== line.locked)
            .map((line) => [1, line.id, { locked: !line.locked }]);
        if (commands.length) {
            vals.line_ids = commands;
        }
        return vals;
    }

    get dirty() {
        return Boolean(this.can.edit) && Object.keys(this.changedInputs).length > 0;
    }

    /** Results on screen belong to other inputs than the ones being edited. */
    get outdated() {
        return this.compared && this.dirty;
    }

    get canPropose() {
        return this.can.submit && !this.dirty && Boolean(this.candidate?.slots);
    }

    get reason() {
        return this.state.reason ?? this.scenario.reason;
    }

    edit(values) {
        Object.assign(this.state.edits, values);
        this.state.error = false;
    }

    onStation(ev) {
        this.edit({ center: Number(ev.target.value) || false });
    }

    onLimit(ev) {
        this.edit({ limit: Number(ev.target.value) });
    }

    onLock(line, ev) {
        this.state.locks[line.id] = ev.target.checked;
        this.state.error = false;
    }

    undoEdits() {
        this.state.edits = {};
        this.state.locks = {};
        this.state.error = false;
    }

    choose(option) {
        this.state.choice = { runId: this.run.id, id: option.id };
        this.state.error = false;
        const result = option.slots
            ? _t("%(late)s, %(changes)s operations changed", {
                  late: this.lateWords(option),
                  changes: option.changes,
              })
            : this.gap;
        this.state.live = `${this.optionTitle(option)}: ${result}`;
    }

    showProposal() {
        this.state.choice = false;
        this.state.live = _t("The proposed plan is shown.");
    }

    chooseOperation(key) {
        this.state.operation = this.state.operation === key ? false : key;
    }

    // -- steps -------------------------------------------------------------------

    /** Run one server step. A second click is ignored while the first one runs. */
    async step(name, at, method, args) {
        if (this.state.busy) {
            return false;
        }
        this.state.busy = name;
        this.state.error = false;
        this.shown = ++this.sent; // Answers requested before this step are out of date.
        let answer = false;
        try {
            answer = await this.orm.call(MODEL, method, [[this.scenarioId], ...args]);
            this.shown = ++this.sent;
        } catch (error) {
            this.state.error = { at, text: this.words(error) };
        }
        if (this.alive) {
            await this.load();
        }
        this.state.busy = false;
        return this.alive && !this.state.error && answer;
    }

    async compare() {
        const vals = this.changedInputs;
        if (await this.step("compare", "inputs", "action_simulate", [vals])) {
            this.undoEdits();
            this.state.choice = false;
            this.state.operation = false;
            this.state.live = _t("Comparing schedules.");
        }
    }

    async submit() {
        const args = [this.candidate.id, this.reason];
        if (await this.step("submit", "decision", "action_submit", args)) {
            this.settle(_t("Plan proposed. A supervisor decides next."));
        }
    }

    async approve() {
        await this.review("approve", "action_approve", [this.candidate.digest]);
    }

    async apply() {
        await this.review("apply", "action_apply", []);
    }

    async review(name, method, args) {
        const answer = await this.step(name, "decision", method, args);
        if (answer) {
            this.settle(answer.message || _t("Plan approved. It is not applied yet."));
        }
    }

    startReject() {
        this.state.rejecting = true;
        setTimeout(() => this.note.el?.focus());
    }

    stopReject() {
        this.state.rejecting = false;
        this.state.error = false;
    }

    async reject() {
        if (await this.step("reject", "decision", "action_reject", [this.state.rejection])) {
            this.state.rejecting = false;
            this.settle(_t("Plan rejected."));
        }
    }

    async revise() {
        const action = await this.step("revise", "decision", "action_revise", []);
        if (action) {
            await this.action.doAction(action, { stackPosition: "replaceCurrentAction" });
        }
    }

    /** The button that was pressed is gone, so keep the keyboard user on the page. */
    settle(message) {
        this.state.live = message;
        this.title.el?.focus({ preventScroll: true });
    }

    // -- navigation --------------------------------------------------------------
    open(model, id) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
        });
    }

    openDetails() {
        return this.open(MODEL, this.scenarioId);
    }

    openList() {
        return this.action.doAction("shift_rescue.action_scenarios", { clearBreadcrumbs: true });
    }

    async print() {
        if (this.state.busy) {
            return;
        }
        this.state.busy = "print";
        try {
            await this.action.doAction("shift_rescue.action_report_handover", {
                additionalContext: { active_id: this.scenarioId, active_ids: [this.scenarioId] },
            });
        } catch (error) {
            this.state.error = { at: "page", text: this.words(error) };
        } finally {
            this.state.busy = false;
        }
    }

    get history() {
        return this.state.data.events.map((event) => ({
            ...event,
            time: stamp(moment(event.at)),
        }));
    }
}

registry.category("actions").add("shift_rescue.workspace", RescueWorkspace);
