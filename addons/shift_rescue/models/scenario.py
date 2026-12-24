"""Recovery scenario: editable inputs, a guarded lifecycle and the review workspace."""
from datetime import timedelta
import logging

from psycopg2 import OperationalError
from pytz import UTC, timezone

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, LockError, UserError, ValidationError

from ..engine import check_problem
from ..engine.codec import plan_from_dict, problem_from_dict
from ..engine.explain import explain
from ..engine.planner import Slot
from .adapter import Clock, digest
from .run import internal, is_internal

_logger = logging.getLogger(__name__)

PLANNER = "shift_rescue.group_planner"
SUPERVISOR = "shift_rescue.group_supervisor"
EDITABLE = {"reason", "workcenter_id", "outage_start", "outage_end", "horizon_start",
            "horizon_end", "step_minutes", "max_changes", "node_limit", "time_limit", "line_ids"}
TRANSITIONS = {
    ("draft", "queued"), ("simulated", "queued"),
    ("queued", "simulated"), ("queued", "draft"), ("simulated", "draft"),
    ("simulated", "submitted"),
    ("submitted", "approved"), ("submitted", "rejected"), ("submitted", "stale"),
    ("approved", "applied"), ("approved", "rejected"), ("approved", "stale"),
    ("approved", "failed"),
}


class ShiftRescueScenario(models.Model):
    _name = "shift.rescue.scenario"
    _description = "ShiftRescue recovery scenario"
    _order = "id desc"
    _check_company_auto = True

    name = fields.Char(required=True, readonly=True, copy=False, default="/")
    company_id = fields.Many2one(
        "res.company", required=True, readonly=True, index=True,
        default=lambda self: self.env.company)
    state = fields.Selection([
        ("draft", "Draft"), ("queued", "Searching"), ("simulated", "Compared"),
        ("submitted", "Awaiting approval"), ("approved", "Approved"), ("applied", "Applied"),
        ("rejected", "Rejected"), ("stale", "Out of date"), ("failed", "Not applied")],
        required=True, readonly=True, default="draft", index=True, copy=False)
    reason = fields.Char(help="Why this recovery is needed. Shown to the approver.")
    workcenter_id = fields.Many2one(
        "mrp.workcenter", "Unavailable work center", check_company=True)
    outage_start = fields.Datetime("Outage starts")
    outage_end = fields.Datetime("Outage ends")
    horizon_start = fields.Datetime(
        "Window starts", compute="_compute_horizon", store=True, readonly=False, precompute=True)
    horizon_end = fields.Datetime(
        "Window ends", compute="_compute_horizon", store=True, readonly=False, precompute=True)
    step_minutes = fields.Selection(
        [("5", "5 minutes"), ("10", "10 minutes"), ("15", "15 minutes"), ("30", "30 minutes"),
         ("60", "60 minutes")], "Time grid", required=True, default="15")
    max_changes = fields.Integer("Compare up to (changes)", required=True, default=4)
    node_limit = fields.Integer("Search nodes per limit", required=True, default=60000)
    time_limit = fields.Integer("Search time (s)", required=True, default=20)
    line_ids = fields.One2many("shift.rescue.line", "scenario_id", "Work orders", copy=False)

    run_ids = fields.One2many("shift.rescue.run", "scenario_id", "Simulation runs", readonly=True)
    run_id = fields.Many2one("shift.rescue.run", "Current run", readonly=True, copy=False)
    candidate_id = fields.Many2one(
        "shift.rescue.candidate", "Proposed plan", readonly=True, copy=False)
    submitted_by_id = fields.Many2one("res.users", "Proposed by", readonly=True, copy=False)
    submitted_at = fields.Datetime("Proposed at", readonly=True, copy=False)
    approved_by_id = fields.Many2one("res.users", "Approved by", readonly=True, copy=False)
    approved_at = fields.Datetime("Approved at", readonly=True, copy=False)
    approved_digest = fields.Char(readonly=True, copy=False)
    applied_by_id = fields.Many2one("res.users", "Applied by", readonly=True, copy=False)
    applied_at = fields.Datetime("Applied at", readonly=True, copy=False)
    result = fields.Json("Applied result", readonly=True, copy=False)
    decision_note = fields.Char("Decision", readonly=True, copy=False)
    revision_of_id = fields.Many2one(
        "shift.rescue.scenario", "Follows", readonly=True, copy=False)
    event_ids = fields.One2many("shift.rescue.event", "scenario_id", "Audit trail", readonly=True)

    # -- defaults and field rules ----------------------------------------------
    @api.depends("line_ids.workorder_id", "outage_start")
    def _compute_horizon(self):
        """Default to the local working day that contains the selected operations."""
        for scenario in self:
            works = scenario.line_ids.workorder_id.filtered(
                lambda wo: wo.date_start and wo.date_finished)
            if not works or (scenario.horizon_start and scenario.horizon_end):
                scenario.horizon_start = scenario.horizon_start
                scenario.horizon_end = scenario.horizon_end
                continue
            calendar = (works[0].workcenter_id.resource_calendar_id
                        or scenario.company_id.resource_calendar_id)
            zone = timezone(calendar.tz or "UTC")
            last = UTC.localize(max(works.mapped("date_finished"))).astimezone(zone)
            midnight = zone.localize(
                last.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
                + timedelta(days=1))
            scenario.horizon_start = min(works.mapped("date_start"))
            scenario.horizon_end = midnight.astimezone(UTC).replace(tzinfo=None)

    @api.constrains("workcenter_id", "outage_start", "outage_end", "horizon_start", "horizon_end")
    def _check_periods(self):
        for scenario in self:
            if scenario.workcenter_id:
                if not (scenario.outage_start and scenario.outage_end):
                    raise ValidationError(self.env._("Set both the start and the end of the outage."))
                if scenario.outage_end <= scenario.outage_start:
                    raise ValidationError(self.env._("The outage must end after it starts."))
            if (scenario.horizon_start and scenario.horizon_end
                    and scenario.horizon_end <= scenario.horizon_start):
                raise ValidationError(self.env._("The planning window must end after it starts."))

    @api.constrains("max_changes", "node_limit", "time_limit")
    def _check_limits(self):
        for scenario in self:
            if not 0 <= scenario.max_changes <= 12:
                raise ValidationError(self.env._("Compare between 0 and 12 changes."))
            if not 1 <= scenario.node_limit <= 500000 or not 1 <= scenario.time_limit <= 60:
                raise ValidationError(self.env._(
                    "Use at most 500,000 search nodes per limit and 60 seconds."))

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal(self):
            for vals in vals_list:
                self._reject_protected(set(vals) - {"company_id"})
                if vals.get("company_id", self.env.company.id) not in self.env.companies.ids:
                    raise AccessError(self.env._("Choose one of your active companies."))
        sequence = self.env["ir.sequence"].sudo()
        scenarios = super().create([
            {**vals, "name": sequence.next_by_code("shift.rescue.scenario")}
            for vals in vals_list])
        for scenario in scenarios:
            scenario._log("created", False, "draft")
        return scenarios

    def write(self, vals):
        if is_internal(self):
            return super().write(vals)
        self._reject_protected(set(vals))
        self._assert_editable()
        result = super().write(vals)
        if set(vals) - {"reason"}:
            self._inputs_changed()
        return result

    def _reject_protected(self, names):
        protected = names - EDITABLE
        if protected:
            raise AccessError(self.env._(
                "These fields change only through the review steps: %s.",
                ", ".join(sorted(protected))))

    def _assert_editable(self):
        for scenario in self:
            if scenario.state not in ("draft", "simulated"):
                raise UserError(self.env._(
                    "%s can no longer be edited. Start a new revision instead.", scenario.name))

    def _inputs_changed(self):
        """Edited inputs detach the last comparison. The run itself is kept."""
        for scenario in self.filtered(lambda s: s.state == "simulated"):
            scenario._transition("draft", self.env._("Inputs changed after the comparison."),
                                 {"run_id": False, "candidate_id": False})

    @api.ondelete(at_uninstall=False)
    def _unlink_never(self):
        raise UserError(self.env._("Scenarios are kept as evidence. Reject them instead."))

    # -- lifecycle ----------------------------------------------------------------
    def _require(self, group, text):
        if not self.env.user.has_group(group):
            raise AccessError(text)
        self.check_access("read")
        for scenario in self:
            if scenario.company_id not in self.env.companies:
                raise AccessError(self.env._(
                    "Activate %s to work on this scenario.", scenario.company_id.name))

    def _claim(self):
        """Lock this scenario and forget cached values read before the lock."""
        self.ensure_one()
        self.flush_recordset()
        try:
            self.sudo().lock_for_update()
        except LockError as error:
            raise UserError(self.env._(
                "%s is being processed by someone else. Refresh in a moment.", self.name)) from error
        self.invalidate_recordset()

    def _log(self, message, old, new, run=False, details=None):
        internal(self.env["shift.rescue.event"]).create([{
            "scenario_id": scenario.id, "user_id": self.env.user.id, "old_state": old,
            "new_state": new, "message": message, "run_id": run.id if run else False,
            "input_version": run.fingerprint if run else False, "details": details or False,
        } for scenario in self])

    def _transition(self, new, message, values=None, details=None):
        self.ensure_one()
        old = self.state
        if (old, new) not in TRANSITIONS:
            raise UserError(self.env._(
                "%(name)s is %(state)s, so this step is not available. Refresh the page.",
                name=self.name, state=dict(
                    self._fields["state"]._description_selection(self.env))[old].lower()))
        run = self.sudo().run_id
        internal(self).write({**(values or {}), "state": new})
        self._log(message, old, new, run, details)

    def _expect(self, *states):
        if self.state not in states:
            labels = dict(self._fields["state"]._description_selection(self.env))
            raise UserError(self.env._(
                "%(name)s is %(state)s, so this step is not available. Refresh the page.",
                name=self.name, state=labels[self.state].lower()))

    def action_simulate(self, vals=None):
        """Save optional input edits, snapshot the live records and queue a search."""
        self.ensure_one()
        self._require(PLANNER, self.env._("Only a recovery planner can compare schedules."))
        self._claim()
        self._expect("draft", "simulated")
        if vals:
            self.write(vals)
        scenario = self.with_company(self.company_id)
        snapshot = scenario.env["shift.rescue.adapter"]._capture(scenario)
        try:
            check_problem(problem_from_dict(snapshot["problem"]))
        except ValueError as error:
            raise UserError(self.env._("These inputs cannot be compared: %s.", error)) from error
        run = internal(self.env["shift.rescue.run"]).create({
            "scenario_id": self.id, "number": len(self.sudo().run_ids) + 1,
            "snapshot": snapshot, "fingerprint": snapshot["fingerprint"],
            "max_changes": min(self.max_changes, len(snapshot["problem"]["operations"])),
            "node_limit": self.node_limit, "time_limit": self.time_limit,
            "requested_by_id": self.env.user.id})
        self._transition("queued", self.env._("Comparison requested."),
                         {"run_id": run.id, "candidate_id": False})
        self.env.ref("shift_rescue.cron_process_runs").sudo()._trigger()
        return {"run_id": run.id}

    def _on_run_finished(self, run):
        """Publish a finished run, unless the planner already asked for another."""
        self.ensure_one()
        if self.state != "queued" or self.sudo().run_id.id != run.id:
            return
        done = run.status == "done"
        scenario = self.with_user(run.requested_by_id)
        scenario._transition(
            "simulated" if done else "draft",
            self.env._("Comparison finished.") if done else run.error)

    def action_submit(self, candidate_id, reason=None):
        """Propose one validated candidate of the current run for approval."""
        self.ensure_one()
        self._require(PLANNER, self.env._("Only a recovery planner can propose a plan."))
        self._claim()
        self._expect("simulated")
        run = self.sudo().run_id
        candidate = run.candidate_ids.filtered(lambda row: row.id == candidate_id)
        if not candidate:
            raise UserError(self.env._("Choose a plan from the latest comparison."))
        if not (candidate.checked and candidate.plan):
            raise UserError(self.env._("This option has no valid plan to propose."))
        if not candidate.changes and not self.workcenter_id:
            raise UserError(self.env._("This plan changes nothing, so there is nothing to approve."))
        text = (reason or self.reason or "").strip()
        if not text:
            raise UserError(self.env._("Write a short reason for the approver."))
        self._transition("submitted", self.env._("Plan proposed."), {
            "reason": text, "candidate_id": candidate.id,
            "submitted_by_id": self.env.user.id, "submitted_at": fields.Datetime.now()},
            {"candidate_id": candidate.id, "digest": candidate.digest})
        return {"status": "submitted"}

    def _require_reviewer(self):
        self._require(SUPERVISOR, self.env._("Only a recovery supervisor can decide on a plan."))
        if self.env.user in (self.sudo().submitted_by_id | self.sudo().run_id.requested_by_id):
            raise AccessError(self.env._("A plan must be decided by someone other than its planner."))

    def action_approve(self, expected_digest):
        """Approve exactly the plan the reviewer has on screen, if it is still valid."""
        self.ensure_one()
        self._require_reviewer()
        self._claim()
        self._expect("submitted")
        candidate = self.sudo().candidate_id
        if not expected_digest or expected_digest != candidate.digest:
            raise UserError(self.env._("The plan on your screen is not the proposed one. Refresh."))
        changes = self._staleness()
        if changes:
            return self._mark_stale(changes)
        self._transition("approved", self.env._("Plan approved."), {
            "approved_by_id": self.env.user.id, "approved_at": fields.Datetime.now(),
            "approved_digest": candidate.digest}, {"digest": candidate.digest})
        return {"status": "approved"}

    def action_reject(self, note):
        self.ensure_one()
        self._require_reviewer()
        self._claim()
        self._expect("submitted", "approved")
        if not (note or "").strip():
            raise UserError(self.env._("Write a short reason for the planner."))
        self._transition("rejected", self.env._("Plan rejected."), {"decision_note": note.strip()})
        return {"status": "rejected"}

    def action_apply(self):
        """Write the approved plan to Odoo once, or change nothing at all."""
        self.ensure_one()
        self._require_reviewer()
        self._claim()
        if self.state == "applied":
            return {"status": "applied", "repeated": True, "message": self.env._(
                "This plan was already applied. Nothing was changed again.")}
        self._expect("approved")
        scenario = self.with_company(self.company_id)
        run, candidate = self.sudo().run_id, self.sudo().candidate_id
        if self.approved_digest != digest(
                [run.fingerprint, candidate.kind, candidate.change_limit, candidate.plan]):
            raise UserError(self.env._("The approved plan does not match its record."))
        native = scenario.env["shift.rescue.native"]
        try:
            native._lock(run.snapshot)
        except LockError as error:
            raise UserError(self.env._(
                "Someone is changing these work orders right now. Try again in a moment.")) from error
        self.env.invalidate_all()
        changes = scenario._staleness()
        if changes:
            return self._mark_stale(changes)
        try:
            with self.env.cr.savepoint():
                result = native._apply(scenario, run.snapshot, candidate.plan)
        except OperationalError:
            raise  # Odoo restarts the request with fresh data.
        except Exception as error:
            self.env.invalidate_all()
            expected = isinstance(error, UserError)
            if not expected:
                _logger.exception("ShiftRescue %s was rolled back", self.name)
            text = str(error) if expected else self.env._(
                "Odoo could not store the plan. Every change was undone.")
            self._transition("failed", text, {"decision_note": text})
            return {"status": "failed", "message": text}
        self._transition("applied", self.env._("Plan applied."), {
            "applied_by_id": self.env.user.id, "applied_at": fields.Datetime.now(),
            "result": result}, result)
        return {"status": "applied", "repeated": False, "message": self.env._(
            "Plan applied. %s operations changed.",
            sum(row["moved"] for row in result["operations"]))}

    def action_revise(self):
        """Open a new draft on the current records. History stays untouched."""
        self.ensure_one()
        self._require(PLANNER, self.env._("Only a recovery planner can start a revision."))
        works = self.sudo().line_ids.workorder_id.with_env(self.env)
        # Started orders run at real times, off the grid. They stay as occupied time.
        begun = works.production_id.filtered(lambda mo: any(
            wo.state == "progress" or wo.time_ids for wo in mo.workorder_ids))
        works = works.filtered(
            lambda wo: wo.state in ("blocked", "ready") and wo.production_id not in begun)
        if not works:
            raise UserError(self.env._(
                "Work on all of these orders has started or ended, so nothing is left to plan."))
        locked = self.line_ids.filtered("locked").workorder_id
        revision = self.create({
            "reason": self.reason, "workcenter_id": self.workcenter_id.id,
            "outage_start": self.outage_start, "outage_end": self.outage_end,
            "horizon_start": self.horizon_start, "horizon_end": self.horizon_end,
            "step_minutes": self.step_minutes, "max_changes": self.max_changes,
            "node_limit": self.node_limit, "time_limit": self.time_limit,
            "line_ids": [Command.create({"workorder_id": wo.id, "locked": wo in locked})
                         for wo in works]})
        internal(revision).write({"revision_of_id": self.id})
        return revision.action_open_workspace()

    # -- staleness ----------------------------------------------------------------
    def _staleness(self):
        """Compare the live records with the snapshot. Return readable differences."""
        old = self.sudo().run_id.snapshot
        try:
            new = self.env["shift.rescue.adapter"]._capture(self)
        except (UserError, AccessError) as error:
            # Started work usually leaves the grid. Name that cause, not the symptom.
            return self._progress_since(old) or [str(error)]
        changes = []
        if new["fingerprint"] != old["fingerprint"]:
            changes = self._differences(old, new) or [self.env._("The planning data changed.")]
        plan = plan_from_dict(self.sudo().candidate_id.plan)
        for op in problem_from_dict(old["problem"]).operations:
            slot = plan[op.key]
            if slot != op.original and slot.start < new["not_before"]:
                changes.append(self.env._(
                    "The planned start of %s has already passed.", self._label(old, op.key)))
        return changes

    def _progress_since(self, old):
        """Work orders whose status changed after the snapshot."""
        found = []
        for row in old["native"]:
            work = self.env["mrp.workorder"].browse(row["workorder"]).exists()
            name = self._label(old, f"wo:{row['workorder']:08d}")
            if not work or work.state == "cancel":
                found.append(self.env._("%s was cancelled.", name))
            elif work.state == "done":
                found.append(self.env._("%s is finished.", name))
            elif work.state == "progress" != row["state"]:
                found.append(self.env._("%s has started.", name))
        return found

    def _label(self, snapshot, key):
        labels = snapshot["labels"]
        row = labels["operations"].get(key)
        return f"{labels['orders'][row['order']]['name']} - {row['name']}" if row else key

    def _differences(self, old, new):
        _ = self.env._
        before = {row["key"]: row for row in old["problem"]["operations"]}
        after = {row["key"]: row for row in new["problem"]["operations"]}
        states = {row["workorder"]: row for row in old["native"]}
        found = self._progress_since(old)
        for key in sorted(before.keys() | after.keys()):
            name = self._label(old if key in before else new, key)
            if key not in after or key not in before:
                found.append(_("%s entered or left the open work.", name))
            elif before[key]["original"] != after[key]["original"]:
                found.append(_("%s was rescheduled.", name))
            elif before[key]["release"] != after[key]["release"]:
                found.append(_("The material date of %s changed.", name))
            elif before[key] != after[key]:
                found.append(_("The status or options of %s changed.", name))
        for row in new["native"]:
            previous = states.get(row["workorder"])
            if previous and previous != row and row["state"] == previous["state"]:
                found.append(_("Progress or quantity of %s changed.",
                               self._label(new, f"wo:{row['workorder']:08d}")))
        if old["problem"]["deadlines"] != new["problem"]["deadlines"]:
            found.append(_("An order deadline changed."))
        if old["problem"]["windows"] != new["problem"]["windows"]:
            found.append(_("Working hours changed."))
        if old["problem"]["blocked"] != new["problem"]["blocked"] or old["outage"] != new["outage"]:
            found.append(_("A booking or time off changed on one of the work centers."))
        return list(dict.fromkeys(found))

    def _mark_stale(self, changes):
        text = self.env._("Not applied, the plan is out of date. %s", " ".join(changes[:5]))
        self._transition("stale", text, {"decision_note": text}, {"changes": changes})
        return {"status": "stale", "message": text, "changes": changes}

    # -- client -------------------------------------------------------------------
    def action_open_workspace(self):
        self.ensure_one()
        return {"type": "ir.actions.client", "tag": "shift_rescue.workspace",
                "name": self.name, "params": {"scenario_id": self.id},
                "context": {"active_id": self.id}}

    def get_workspace(self):
        """Everything the review screen and the handover show, from stored data."""
        self.ensure_one()
        self.check_access("read")
        row = self.sudo()
        user = self.env.user
        planner, supervisor = user.has_group(PLANNER), user.has_group(SUPERVISOR)
        own = user in (row.submitted_by_id | row.run_id.requested_by_id)
        decides = supervisor and not own
        when = fields.Datetime.to_string
        states = dict(self._fields["state"]._description_selection(self.env))
        run = row.run_id
        return {
            "scenario": {
                "id": row.id, "name": row.name, "state": row.state,
                "state_label": states[row.state], "reason": row.reason or "",
                "company": row.company_id.name, "decision_note": row.decision_note or "",
                "changes": row.state == "stale" and (
                    row.event_ids[:1].details or {}).get("changes") or [],
                "outage": row.workcenter_id and {
                    "center_id": row.workcenter_id.id, "center": row.workcenter_id.name,
                    "start": when(row.outage_start), "end": when(row.outage_end)} or False,
                "horizon": {"start": when(row.horizon_start), "end": when(row.horizon_end)},
                "step": int(row.step_minutes), "max_changes": row.max_changes,
                "submitted_by": row.submitted_by_id.name or False,
                "submitted_at": when(row.submitted_at),
                "approved_by": row.approved_by_id.name or False,
                "approved_at": when(row.approved_at),
                "applied_by": row.applied_by_id.name or False, "applied_at": when(row.applied_at),
                "revision_of": row.revision_of_id and {
                    "id": row.revision_of_id.id, "name": row.revision_of_id.name} or False,
            },
            "permissions": {
                "edit": planner and row.state in ("draft", "simulated"),
                "simulate": planner and row.state in ("draft", "simulated"),
                "submit": planner and row.state == "simulated",
                "approve": decides and row.state == "submitted",
                "reject": decides and row.state in ("submitted", "approved"),
                "apply": decides and row.state == "approved",
                "revise": planner and row.state in ("applied", "rejected", "stale", "failed"),
                "native": self.env["mrp.workorder"].has_access("read"),
                "own_proposal": bool(supervisor and own),
            },
            "lines": [{
                "id": line.id, "workorder_id": line.workorder_id.id,
                "name": line.workorder_id.display_name, "locked": line.locked,
                "center": line.workorder_id.workcenter_id.name,
                "start": when(line.workorder_id.date_start),
                "end": when(line.workorder_id.date_finished),
                "due": when(line.production_id.date_deadline),
            } for line in row.line_ids],
            "run": run and self._run_payload(run) or False,
            "selected_candidate_id": row.candidate_id.id or False,
            "result": row.result or False,
            "events": [{
                "id": event.id, "at": when(event.create_date), "by": event.user_id.name,
                "message": event.message, "state": states.get(event.new_state, event.new_state),
            } for event in row.event_ids],
        }

    def _run_payload(self, run):
        data = run.snapshot
        clock = Clock(fields.Datetime.to_datetime(data["origin"]), data["problem"]["step"])
        problem = problem_from_dict(data["problem"])
        labels, outage = data["labels"], data["outage"]
        when = lambda minutes: fields.Datetime.to_string(clock.moment(minutes))  # noqa: E731
        stops = [Slot(outage["center"], outage["start"], outage["end"])] if outage else []
        used = {op.original.center for op in problem.operations} | {
            center for op in problem.operations for center, _length in op.durations}
        candidates = []
        for candidate in run.candidate_ids.sorted(lambda c: (c.kind == "baseline", c.change_limit)):
            candidates.append(self._candidate_payload(candidate, problem, labels, stops, when))
        searched = [c for c in candidates if c["kind"] == "search"]
        for index, option in enumerate(searched):
            option["next"] = self._next_tradeoff(option, searched[index + 1:])
        return {
            "id": run.id, "number": run.number, "status": run.status, "error": run.error or False,
            "input_version": run.fingerprint[:12], "captured_at": data["captured_at"],
            "node_limit": run.node_limit, "time_limit": run.time_limit,
            "elapsed_ms": run.elapsed_ms, "tz": data["tz"], "step": problem.step,
            "horizon": {"start": when(0), "end": when(data["horizon"])},
            "outage": outage and {
                "center": outage["center"], "start": when(outage["start"]),
                "end": when(outage["end"]), "native": bool(outage["covered_by"])} or False,
            "centers": [{
                "key": key, "id": row["id"], "name": row["name"],
                "windows": [{"start": when(w.start), "end": when(w.end)}
                            for w in problem.windows if w.center == key],
                "blocked": [{"start": when(start), "end": when(end), "kind": kind}
                            for center, start, end, kind in labels["blocks"] if center == key],
            } for key, row in sorted(labels["centers"].items())
                if key in used or (outage and key == outage["center"])],
            "operations": [{
                "key": op.key, "workorder_id": labels["operations"][op.key]["id"],
                "name": labels["operations"][op.key]["name"], "order": op.order,
                "production_id": labels["orders"][op.order]["id"],
                "order_name": labels["orders"][op.order]["name"],
                "center": op.original.center, "start": when(op.original.start),
                "end": when(op.original.end), "fixed": op.fixed,
                "fixed_reason": labels["operations"][op.key]["fixed"],
                "release": when(op.release) if op.release else False, "after": list(op.after),
                "due": when(problem.deadlines[op.order]),
            } for op in sorted(problem.operations, key=lambda o: (o.order, o.original.start))],
            "orders": [{
                "key": key, "id": labels["orders"][key]["id"], "name": labels["orders"][key]["name"],
                "product": labels["orders"][key]["product"], "due": when(due),
            } for key, due in sorted(problem.deadlines.items())],
            "candidates": candidates,
        }

    def _candidate_payload(self, candidate, problem, labels, stops, when):
        data = {
            "id": candidate.id, "kind": candidate.kind, "limit": candidate.change_limit,
            "name": candidate.display_name, "status": candidate.status,
            "status_label": dict(candidate._fields["status"]._description_selection(
                self.env))[candidate.status],
            "late_orders": candidate.late_orders, "late_minutes": candidate.late_minutes,
            "changes": candidate.changes, "drift": candidate.drift, "nodes": candidate.nodes,
            "elapsed_ms": candidate.elapsed_ms, "digest": candidate.digest or False,
            "slots": False, "orders": False, "next": False}
        if not candidate.plan:
            return data
        plan = plan_from_dict(candidate.plan)
        reasons = explain(problem, plan, stops)
        finish = {}
        for op in problem.operations:
            finish[op.order] = max(finish.get(op.order, 0), plan[op.key].end)
        data["slots"] = {op.key: {
            "center": plan[op.key].center, "start": when(plan[op.key].start),
            "end": when(plan[op.key].end), "changed": plan[op.key] != op.original,
            "reason": self._word_reason(op, reasons[op.key], labels),
        } for op in problem.operations}
        data["orders"] = {key: {
            "finish": when(finish[key]), "late_minutes": max(0, finish[key] - due),
        } for key, due in problem.deadlines.items()}
        return data

    def _word_reason(self, op, reason, labels):
        _ = self.env._

        def name(key):
            return self._label({"labels": labels}, key)

        cause = reason["cause"]
        words = {
            "kept": lambda: _("Keeps its original slot."),
            "fixed": lambda: {
                "started": _("Already started, so it stays."),
                "locked": _("Locked commitment, so it stays."),
            }.get(labels["operations"][op.key]["fixed"], _("Not selected for change, so it stays.")),
            "outage": lambda: _("Its original slot falls in the outage."),
            "release": lambda: _("Its material arrives after the original start."),
            "blocked": lambda: _("Its original slot is no longer available."),
            "predecessor": lambda: _("%s now ends after the original start.", name(cause["by"])),
            "station": lambda: _("%s takes over its original slot.", name(cause["by"])),
            "choice": lambda: _("Moving it improves the plan."),
        }
        text = [words[cause["code"]]()]
        for hold in reason["holds"]:
            code = hold["code"]
            if code == "release":
                text.append(_("Cannot start before its material is available."))
            elif code == "predecessor":
                text.append(_("Starts as soon as %s ends.", name(hold["by"])))
            elif code == "station":
                text.append(_("Waits for %s to free the station.", name(hold["by"])))
            elif code == "blocked":
                text.append(_("Starts when the station is available again."))
        return " ".join(text)

    def _next_tradeoff(self, option, larger):
        _ = self.env._
        base = (option["late_orders"], option["late_minutes"]) if option["slots"] else None
        for other in larger:
            if not other["slots"]:
                continue
            extra = other["limit"] - option["limit"]
            if base is None:
                return {"limit": other["limit"], "text": _(
                    "Allow %s more changes to get a working plan.", extra) if extra > 1
                    else _("Allow one more change to get a working plan.")}
            if (other["late_orders"], other["late_minutes"]) < base:
                saved = base[1] - other["late_minutes"]
                if extra == 1:
                    text = _("One more change brings late orders from %(old)s to %(new)s "
                             "and saves %(saved)s late minutes.",
                             old=base[0], new=other["late_orders"], saved=saved)
                else:
                    text = _("%(extra)s more changes bring late orders from %(old)s to %(new)s "
                             "and save %(saved)s late minutes.", extra=extra,
                             old=base[0], new=other["late_orders"], saved=saved)
                return {"limit": other["limit"], "text": text}
        return False


class ShiftRescueLine(models.Model):
    _name = "shift.rescue.line"
    _description = "ShiftRescue selected work order"
    _order = "scenario_id, id"
    _check_company_auto = True

    scenario_id = fields.Many2one(
        "shift.rescue.scenario", required=True, index=True, ondelete="cascade")
    company_id = fields.Many2one(related="scenario_id.company_id", store=True, index=True)
    workorder_id = fields.Many2one(
        "mrp.workorder", "Work order", required=True, ondelete="cascade", check_company=True)
    production_id = fields.Many2one(related="workorder_id.production_id", string="Order")
    workcenter_id = fields.Many2one(related="workorder_id.workcenter_id", string="Station")
    date_start = fields.Datetime(related="workorder_id.date_start")
    date_finished = fields.Datetime(related="workorder_id.date_finished")
    locked = fields.Boolean(help="Keep this operation exactly where it is.")

    _workorder_unique = models.Constraint(
        "unique(scenario_id, workorder_id)", "Each work order can be added once.")

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not is_internal(self):
            lines._guard()
        return lines

    def write(self, vals):
        if not is_internal(self):
            if set(vals) - {"locked", "workorder_id"}:
                raise AccessError(self.env._("Only the work order and its lock can be edited."))
            self._guard()
        return super().write(vals)

    def unlink(self):
        if not is_internal(self):
            self._guard()
        return super().unlink()

    def _guard(self):
        self.scenario_id._assert_editable()
        self.scenario_id._inputs_changed()


class MrpWorkorder(models.Model):
    _inherit = "mrp.workorder"

    def action_rescue_plan(self, values=None):
        """Create a draft recovery for the selected work orders and open it."""
        scenarios = self.env["shift.rescue.scenario"]
        scenarios._require(PLANNER, self.env._("Only a recovery planner can start a recovery."))
        self.check_access("read")
        if len(self.company_id) != 1:
            raise UserError(self.env._("Select work orders of one company."))
        scenario = scenarios.with_company(self.company_id).create({
            **(values or {}), "company_id": self.company_id.id,
            "line_ids": [Command.create({"workorder_id": wo.id}) for wo in self]})
        return scenario.action_open_workspace()
