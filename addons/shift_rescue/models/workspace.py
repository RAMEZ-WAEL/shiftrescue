"""What the recovery page shows. Reads a scenario and never changes one.

The page takes every decision, number and sentence from here. It only draws them.
"""
from odoo import fields, models

from ..engine.codec import plan_from_dict, problem_from_dict
from ..engine.explain import explain
from ..engine.insight import bottleneck, risk, root_cause, slack, station_load
from ..engine.planner import Slot
from .adapter import Clock, stops_of
from .scenario import PLANNER, SUPERVISOR


class ShiftRescueScenario(models.Model):
    _inherit = "shift.rescue.scenario"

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
                "periods": [{
                    "id": period.id, "kind": period.kind, "center_id": period.workcenter_id.id,
                    "center": period.workcenter_id.name, "start": when(period.date_start),
                    "end": when(period.date_end)} for period in row.period_ids],
                "conflicts": self.env["shift.rescue.native"].sudo()._conflicts(row.result)
                if row.state == "applied" and row.result else [],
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
        labels, stops_data = data["labels"], stops_of(data)
        outage = stops_data[0] if stops_data else None
        when = lambda minutes: fields.Datetime.to_string(clock.moment(minutes))  # noqa: E731
        stops = [Slot(stop["center"], stop["start"], stop["end"]) for stop in stops_data]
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
            "limits": run.limits or list(range(run.max_changes + 1)), "what_if": run.what_if,
            "stations": self._load_payload(
                problem, {op.key: op.original for op in problem.operations}),
            "stops": [{"center": stop["center"], "start": when(stop["start"]),
                       "end": when(stop["end"]), "native": bool(stop["covered_by"])}
                      for stop in stops_data],
            "extra": [{"center": row["center"], "start": when(row["start"]), "end": when(row["end"])}
                      for row in data.get("extra", [])],
            "running": sorted(f"{row['order']} - {row['name']}"
                              for row in labels.get("running", {}).values()),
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
                if key in used or key in {stop.center for stop in stops}],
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
            "engine": candidate.engine or False, "reproducible": candidate.reproducible,
            "bounds": [candidate.bound_late_orders, candidate.bound_late_minutes]
            if candidate.bounded else False,
            "slots": False, "orders": False, "next": False, "stations": False, "bottleneck": False}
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
            "root": self._word_root(op.key, reasons, labels) if plan[op.key] != op.original else "",
        } for op in problem.operations}
        left = slack(problem, plan)
        data["stations"] = self._load_payload(problem, plan)
        held = bottleneck(problem, plan, reasons)
        if held:
            name = labels["centers"][held[0]]["name"]
            data["bottleneck"] = {"center": held[0], "basis": held[1], "text": self.env._(
                "%s holds up the late orders.", name) if held[1] == "late" else self.env._(
                "%s has the highest load.", name)}
        data["orders"] = {key: {
            "finish": when(finish[key]), "late_minutes": max(0, finish[key] - due),
            "slack": left[key], "risk": risk(left[key]),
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

    def _word_root(self, key, reasons, labels):
        """One sentence from the event that started the chain to this operation."""
        path, cause = root_cause(key, reasons)
        if len(path) == 1:
            return ""
        first = {
            "outage": self.env._("a station stop"), "release": self.env._("late material"),
            "blocked": self.env._("a blocked station"),
        }.get(cause, self.env._("the search for a better plan"))
        steps = [self._label({"labels": labels}, step) for step in reversed(path)]
        return self.env._("Chain: %(cause)s, then %(steps)s.", cause=first,
                          steps=self.env._(", then ").join(steps))

    def _load_payload(self, problem, plan):
        return {key: {"available": row["available"], "busy": row["busy"], "lost": row["lost"],
                      "percent": row["percent"]} for key, row in station_load(problem, plan).items()}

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
                text = self._word_tradeoff(
                    extra, base, (other["late_orders"], other["late_minutes"]))
                return {"limit": other["limit"], "text": text}
        return False

    def _word_tradeoff(self, extra, base, better):
        """Say what a larger limit gains and what it costs.

        Fewer late orders rank first, so a better plan can have more late minutes in total.
        """
        _ = self.env._
        (old, before), (new, after) = base, better
        change = abs(before - after)
        minutes = _("1 late minute") if change == 1 else _("%s late minutes", change)
        if new == old:
            if extra == 1:
                return _("One more change saves %(minutes)s. Late orders stay at %(old)s.",
                         minutes=minutes, old=old)
            return _("%(extra)s more changes save %(minutes)s. Late orders stay at %(old)s.",
                     extra=extra, minutes=minutes, old=old)
        if after < before:
            if extra == 1:
                return _("One more change brings late orders from %(old)s to %(new)s "
                         "and saves %(minutes)s.", old=old, new=new, minutes=minutes)
            return _("%(extra)s more changes bring late orders from %(old)s to %(new)s "
                     "and save %(minutes)s.", extra=extra, old=old, new=new, minutes=minutes)
        if after > before:
            if extra == 1:
                return _("One more change brings late orders from %(old)s to %(new)s, "
                         "but adds %(minutes)s in total.", old=old, new=new, minutes=minutes)
            return _("%(extra)s more changes bring late orders from %(old)s to %(new)s, "
                     "but add %(minutes)s in total.",
                     extra=extra, old=old, new=new, minutes=minutes)
        if extra == 1:
            return _("One more change brings late orders from %(old)s to %(new)s. "
                     "Total late minutes stay the same.", old=old, new=new)
        return _("%(extra)s more changes bring late orders from %(old)s to %(new)s. "
                 "Total late minutes stay the same.", extra=extra, old=old, new=new)
