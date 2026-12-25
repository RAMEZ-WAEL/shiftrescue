"""Recovery scenario: its fields, a guarded lifecycle and the check for outdated inputs."""
from datetime import timedelta
import logging

from psycopg2 import OperationalError
from pytz import UTC, timezone

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, LockError, UserError, ValidationError

from ..engine import check_problem
from ..engine.codec import plan_from_dict, problem_from_dict
from .adapter import digest, solver_path, stops_of
from .run import internal, is_internal

_logger = logging.getLogger(__name__)

PLANNER = "shift_rescue.group_planner"
SUPERVISOR = "shift_rescue.group_supervisor"
EDITABLE = {"reason", "workcenter_id", "outage_start", "outage_end", "horizon_start",
            "horizon_end", "step_minutes", "max_changes", "node_limit", "time_limit", "line_ids",
            "period_ids"}
MOST_OPTIONS = 13  # Change limits compared in one run.
# Every limit takes a share of the search time. For large selections, few good answers
# are worth more than many weak ones. docs/benchmark.md has the measurements.
LARGE, LARGE_OPTIONS = 50, 5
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
    period_ids = fields.One2many(
        "shift.rescue.period", "scenario_id", "More stops and assumptions", copy=False)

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
            if not 0 <= scenario.max_changes <= 250:
                raise ValidationError(self.env._("Compare between 0 and 250 changes."))
            if not 1 <= scenario.node_limit <= 500000 or not 1 <= scenario.time_limit <= 120:
                raise ValidationError(self.env._(
                    "Use at most 500,000 search nodes per limit and 120 seconds."))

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

    @staticmethod
    def _limits(most, operations=0):
        """Every limit if there are few, otherwise evenly spaced ones."""
        options = LARGE_OPTIONS if operations > LARGE else MOST_OPTIONS
        if most < options:
            return list(range(most + 1))
        return sorted({round(index * most / (options - 1)) for index in range(options)})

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
            check_problem(problem_from_dict(snapshot["problem"]), cpsat=bool(solver_path()))
        except ValueError as error:
            raise UserError(self.env._("These inputs cannot be compared: %s.", error)) from error
        most = min(self.max_changes, len(snapshot["problem"]["operations"]))
        run = internal(self.env["shift.rescue.run"]).create({
            "scenario_id": self.id, "number": len(self.sudo().run_ids) + 1,
            "snapshot": snapshot, "fingerprint": snapshot["fingerprint"],
            "max_changes": most, "limits": self._limits(most, len(snapshot["problem"]["operations"])),
            "what_if": bool(snapshot["extra"]),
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
        if run.what_if:
            raise UserError(self.env._(
                "This comparison assumes extra working time that is not in the calendar. "
                "Add it to the working hours in Odoo, remove the assumption and compare again."))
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
        changes = scenario._staleness(native._current_view(scenario))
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
                         for wo in works],
            "period_ids": [Command.create({
                "kind": row.kind, "workcenter_id": row.workcenter_id.id,
                "date_start": row.date_start, "date_end": row.date_end})
                for row in self.period_ids]})
        internal(revision).write({"revision_of_id": self.id})
        return revision.action_open_workspace()

    # -- staleness ----------------------------------------------------------------
    def _capture_or_reason(self):
        """(snapshot, input version), or (None, why the records cannot be captured)."""
        try:
            snapshot = self.env["shift.rescue.adapter"]._capture(self)
        except (UserError, AccessError) as error:
            return None, str(error)
        return snapshot, snapshot["fingerprint"]

    def _staleness(self, view=None):
        """Compare the live records with the snapshot. Return readable differences."""
        old = self.sudo().run_id.snapshot
        new, reason = view or self._capture_or_reason()
        if new is None:
            # Started work usually leaves the grid. Name that cause, not the symptom.
            return self._progress_since(old) or [reason]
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
        works = self.env["mrp.workorder"].browse(
            [row["workorder"] for row in old["native"]]).exists()
        by_id = {work.id: work for work in works}
        for row in old["native"]:
            work = by_id.get(row["workorder"])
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
        # Work that started or ended also moves its booking and its order. The reader
        # needs the event, not its consequences.
        changed = {row["workorder"] for row in new["native"] if row.get("running")} - {
            row["workorder"] for row in old["native"] if row.get("running")}
        begun = {order for row in old["problem"]["operations"] for order in [row["order"]]
                 if int(row["key"][3:]) in changed}
        for key in sorted(before.keys() | after.keys()):
            if (before.get(key) or after[key])["order"] in begun:
                continue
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
            if previous and previous != row and row["state"] == previous["state"] and not (
                    row.get("running") or f"mo:{row['production']:08d}" in begun):
                found.append(_("Progress or quantity of %s changed.",
                               self._label(new, f"wo:{row['workorder']:08d}")))
        dues = [{key: due for key, due in data["problem"]["deadlines"].items() if key not in begun}
                for data in (old, new)]
        if dues[0] != dues[1]:
            found.append(_("An order deadline changed."))
        if old["problem"]["windows"] != new["problem"]["windows"]:
            found.append(_("Working hours changed."))
        if not begun and (old["problem"]["blocked"] != new["problem"]["blocked"]
                          or stops_of(old) != stops_of(new)):
            found.append(_("A booking or time off changed on one of the work centers."))
        return list(dict.fromkeys(found))

    def _mark_stale(self, changes):
        text = self.env._("Not applied, the plan is out of date. %s", " ".join(changes[:5]))
        self._transition("stale", text, {"decision_note": text}, {"changes": changes})
        return {"status": "stale", "message": text, "changes": changes}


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
