"""Immutable simulation runs, their candidates and the audit trail."""
import json
import logging
from pathlib import Path
import subprocess
import sys
import time

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from ..engine import check_plan
from ..engine.baseline import delay_in_place
from ..engine.codec import plan_from_dict, plan_to_dict, problem_from_dict
from .adapter import digest, solver_path

_logger = logging.getLogger(__name__)

# Internal writes carry this object in the context. A remote caller can send any
# JSON value as context, but never this identity.
INTERNAL = object()
KEY = "_shift_rescue_internal"
WORKER = Path(__file__).resolve().parents[1] / "engine" / "worker.py"
GRACE_SECONDS = 5


def internal(records):
    return records.sudo().with_context(**{KEY: INTERNAL})


def is_internal(records):
    return records.env.context.get(KEY) is INTERNAL


def solve_in_worker(problem, limits, nodes, seconds):
    """Return (rows, note). Bounded in CPU, memory and wall time by the process."""
    request = json.dumps({"problem": problem, "limits": limits, "nodes": nodes, "seconds": seconds,
                          "solver_path": solver_path(), "progress": True})
    note = False
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(WORKER)], input=request, text=True,
            capture_output=True, timeout=seconds + GRACE_SECONDS, check=False,
            env={"LC_ALL": "C.UTF-8"})
        output = done.stdout
        if done.returncode:
            _logger.warning("ShiftRescue worker exit %s: %s", done.returncode, done.stderr[-2000:])
            note = "stopped"
    except subprocess.TimeoutExpired as error:
        output = (error.stdout or b"").decode() if isinstance(error.stdout, bytes) else (
            error.stdout or "")
        note = "stopped"
    rows = [json.loads(line) for line in output.splitlines(keepends=True) if line.endswith("\n")]
    return rows, note


class ShiftRescueRun(models.Model):
    _name = "shift.rescue.run"
    _description = "ShiftRescue simulation run"
    _order = "id desc"
    _rec_name = "number"

    scenario_id = fields.Many2one(
        "shift.rescue.scenario", required=True, readonly=True, index=True, ondelete="restrict")
    company_id = fields.Many2one(related="scenario_id.company_id", store=True, index=True)
    number = fields.Integer(required=True, readonly=True)
    status = fields.Selection([
        ("queued", "Queued"), ("running", "Searching"), ("done", "Finished"),
        ("failed", "Failed")], required=True, readonly=True, default="queued", index=True)
    snapshot = fields.Json(required=True, readonly=True)
    fingerprint = fields.Char("Input version", required=True, readonly=True)
    max_changes = fields.Integer(required=True, readonly=True)
    limits = fields.Json("Compared change limits", readonly=True)
    what_if = fields.Boolean("Uses assumptions", readonly=True)
    node_limit = fields.Integer(required=True, readonly=True)
    time_limit = fields.Integer("Time limit (s)", required=True, readonly=True)
    requested_by_id = fields.Many2one("res.users", required=True, readonly=True)
    started_at = fields.Datetime(readonly=True)
    finished_at = fields.Datetime(readonly=True)
    elapsed_ms = fields.Float("Elapsed (ms)", readonly=True)
    error = fields.Char(readonly=True)
    candidate_ids = fields.One2many("shift.rescue.candidate", "run_id", readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal(self):
            raise AccessError(self.env._("Simulation runs are created by the planner action."))
        return super().create(vals_list)

    def write(self, vals):
        if not is_internal(self):
            raise AccessError(self.env._("Simulation runs cannot be edited."))
        if any(run.status in ("done", "failed") for run in self):
            raise UserError(self.env._("A finished simulation run is immutable."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_never(self):
        raise UserError(self.env._("Simulation runs are kept as evidence."))

    # -- background work ----------------------------------------------------------
    @api.model
    def _cron_process(self):
        """Solve queued runs outside web requests, one short transaction each."""
        stale = self.search([("status", "=", "running")])
        for run in stale:
            if (fields.Datetime.now() - run.started_at).total_seconds() > run.time_limit + 60:
                run._fail(self.env._("The search process was interrupted. Run it again."))
        queued = self.search([("status", "=", "queued")], order="id")
        for index, run in enumerate(queued):
            internal(run).write({"status": "running", "started_at": fields.Datetime.now()})
            self.env["ir.cron"]._commit_progress(remaining=len(queued) - index)
            run._process()
            self.env["ir.cron"]._commit_progress(1, remaining=len(queued) - index - 1)

    def _process(self):
        """Search every change limit, validate each answer and publish the run."""
        self.ensure_one()
        started = time.monotonic()
        problem = problem_from_dict(self.snapshot["problem"])
        limits = self.limits or list(range(self.max_changes + 1))
        try:
            rows, note = solve_in_worker(
                self.snapshot["problem"], limits, self.node_limit, self.time_limit)
            by_limit = {row["limit"]: row for row in rows}  # The last row counts.
            values = [self._candidate(problem, by_limit.get(limit) or {
                "limit": limit, "status": "unknown", "metrics": None, "nodes": 0,
                "elapsed_ms": 0, "plan": None}) for limit in limits]
            values.append(self._baseline(problem))
        except Exception:  # The run must end in a visible state.
            _logger.exception("ShiftRescue run %s failed", self.id)
            return self._fail(self.env._("The search failed. The server log has the details."))
        internal(self.env["shift.rescue.candidate"]).create(values)
        internal(self).write({
            "status": "done", "finished_at": fields.Datetime.now(),
            "elapsed_ms": round(1000 * (time.monotonic() - started), 1),
            "error": self.env._("The search was stopped at its resource limit.") if note else False})
        self.scenario_id._on_run_finished(self)

    def _candidate(self, problem, row):
        plan = row["plan"]
        if plan is not None:
            metrics = check_plan(problem, plan_from_dict(plan), row["limit"])
            if list(metrics) != list(row["metrics"]):
                raise ValueError("The worker reported different metrics")
        values = self._values("search", row["limit"], row["status"], row["metrics"], plan,
                              row["nodes"], row["elapsed_ms"])
        bounds = row.get("bounds")
        if bounds and row["metrics"] and tuple(row["metrics"][:2]) < tuple(bounds):
            raise ValueError("The worker claims a bound that its own plan beats")
        return {**values, "engine": row.get("engine"), "reproducible": row.get("reproducible", True),
                "bounded": bool(bounds), "bound_late_orders": bounds[0] if bounds else 0,
                "bound_late_minutes": bounds[1] if bounds else 0}

    def _baseline(self, problem):
        started = time.monotonic()
        plan = delay_in_place(problem)
        metrics = plan and check_plan(problem, plan, len(problem.operations))
        return self._values(
            "baseline", len(problem.operations), "feasible" if plan else "unknown", metrics,
            plan and plan_to_dict(plan), 0, round(1000 * (time.monotonic() - started), 1))

    def _values(self, kind, limit, status, metrics, plan, nodes, elapsed):
        late, minutes, moves, drift = metrics or (0, 0, 0, 0)
        return {
            "run_id": self.id, "kind": kind, "change_limit": limit, "status": status,
            "late_orders": late, "late_minutes": minutes, "changes": moves, "drift": drift,
            "nodes": nodes, "elapsed_ms": elapsed, "plan": plan or False, "checked": bool(plan),
            "digest": digest([self.fingerprint, kind, limit, plan]) if plan else False,
        }

    def _fail(self, message):
        internal(self).write({"status": "failed", "error": message,
                              "finished_at": fields.Datetime.now()})
        self.scenario_id._on_run_finished(self)


class ShiftRescueCandidate(models.Model):
    _name = "shift.rescue.candidate"
    _description = "ShiftRescue recovery candidate"
    _order = "run_id desc, kind desc, change_limit"

    run_id = fields.Many2one(
        "shift.rescue.run", required=True, readonly=True, index=True, ondelete="restrict")
    company_id = fields.Many2one(related="run_id.company_id", store=True, index=True)
    kind = fields.Selection([("search", "Change limit"), ("baseline", "Delay in place")],
                            required=True, readonly=True)
    change_limit = fields.Integer(readonly=True)
    status = fields.Selection([
        ("optimal", "Proven best in this window"), ("feasible", "Best found, not proven"),
        ("infeasible", "Proven impossible"), ("unknown", "No answer within the limit")],
        required=True, readonly=True)
    late_orders = fields.Integer(readonly=True)
    late_minutes = fields.Integer(readonly=True)
    changes = fields.Integer("Changed operations", readonly=True)
    drift = fields.Integer("Total start shift (min)", readonly=True)
    nodes = fields.Integer("Search nodes", readonly=True)
    engine = fields.Selection([
        ("exact", "Exhaustive search"), ("cpsat", "Constraint solver (OR-Tools CP-SAT)"),
        ("local", "Local search")], "Search method", readonly=True)
    reproducible = fields.Boolean(
        readonly=True, default=True, help="Off when the wall clock ended the search.")
    bounded = fields.Boolean("Has a proven bound", readonly=True)
    bound_late_orders = fields.Integer("Proven minimum of late orders", readonly=True)
    bound_late_minutes = fields.Integer("Proven minimum of late minutes", readonly=True)
    elapsed_ms = fields.Float("Elapsed (ms)", readonly=True)
    plan = fields.Json(readonly=True)
    checked = fields.Boolean("Independently checked", readonly=True)
    digest = fields.Char(readonly=True)

    @api.depends("kind", "change_limit")
    def _compute_display_name(self):
        for row in self:
            row.display_name = (self.env._("Delay in place") if row.kind == "baseline"
                                else self.env._("At most %s changes", row.change_limit))

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal(self):
            raise AccessError(self.env._("Candidates are created by a simulation run."))
        return super().create(vals_list)

    def write(self, vals):
        raise UserError(self.env._("Candidates are immutable."))

    @api.ondelete(at_uninstall=False)
    def _unlink_never(self):
        raise UserError(self.env._("Candidates are kept as evidence."))


class ShiftRescueEvent(models.Model):
    _name = "shift.rescue.event"
    _description = "ShiftRescue audit event"
    _order = "id desc"

    scenario_id = fields.Many2one(
        "shift.rescue.scenario", required=True, readonly=True, index=True, ondelete="restrict")
    company_id = fields.Many2one(related="scenario_id.company_id", store=True, index=True)
    run_id = fields.Many2one("shift.rescue.run", readonly=True)
    user_id = fields.Many2one("res.users", required=True, readonly=True)
    old_state = fields.Char(readonly=True)
    new_state = fields.Char(readonly=True)
    message = fields.Char(readonly=True)
    input_version = fields.Char(readonly=True)
    details = fields.Json(readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal(self):
            raise AccessError(self.env._("Audit events are written by ShiftRescue only."))
        return super().create(vals_list)

    def write(self, vals):
        raise UserError(self.env._("Audit events are immutable."))

    @api.ondelete(at_uninstall=False)
    def _unlink_never(self):
        raise UserError(self.env._("Audit events are kept as evidence."))
