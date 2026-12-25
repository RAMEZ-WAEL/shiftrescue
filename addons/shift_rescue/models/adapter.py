"""Read native manufacturing records into an engine problem. Never writes them.

Work orders, dates and materials are read with the acting user's rights. Only
occupied time is read with elevated rights, because a shared work center can
hold bookings of a company the user cannot see. Those bookings carry no name.
"""
from datetime import timedelta
import hashlib
import json
import os

from pytz import UTC, timezone

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

from ..engine import Operation, Problem, Slot
from ..engine.codec import problem_to_dict

SNAPSHOT_VERSION = 2
MAX_HORIZON = timedelta(days=14)
EPOCH = fields.Datetime.to_datetime("2000-01-01 00:00:00")
OPEN_STATES = ("blocked", "ready", "progress")


def solver_path():
    """Directory with OR-Tools, set by the server administrator. Never by a user."""
    path = os.environ.get("SHIFT_RESCUE_SOLVER_PATH")
    return path if path and os.path.isdir(os.path.join(path, "ortools")) else None


def max_operations():
    """Without OR-Tools only the built-in search is available."""
    return 250 if solver_path() else 32


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def stops_of(snapshot):
    """Every simulated stop. Snapshots of version 1 held a single one."""
    if "stops" in snapshot:
        return snapshot["stops"]
    return [snapshot["outage"]] if snapshot["outage"] else []


def center_key(center):
    return f"wc:{center.id:08d}"


def work_key(workorder):
    return f"wo:{workorder.id:08d}"


def order_key(production):
    return f"mo:{production.id:08d}"


class Clock:
    """Whole minutes from a grid-aligned UTC origin."""

    def __init__(self, start, step):
        self.step = step
        self.origin = start - timedelta(seconds=(start - EPOCH).total_seconds() % (60 * step))

    def exact(self, moment):
        """Minutes for a moment that must be on the grid, otherwise None."""
        seconds = (moment - self.origin).total_seconds()
        return int(seconds // 60) if seconds % (60 * self.step) == 0 else None

    def down(self, moment):
        return int((moment - self.origin).total_seconds() // (60 * self.step)) * self.step

    def up(self, moment):
        return -int(-(moment - self.origin).total_seconds() // (60 * self.step)) * self.step

    def moment(self, minutes):
        return self.origin + timedelta(minutes=minutes)


def naive(moment):
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


class ShiftRescueAdapter(models.AbstractModel):
    _name = "shift.rescue.adapter"
    _description = "ShiftRescue snapshot adapter"

    @api.model
    def _capture(self, scenario):
        """Return a JSON-ready snapshot of everything the decision depends on."""
        company = scenario.company_id
        if company not in self.env.companies:
            raise AccessError(self.env._("Activate %s to work on this scenario.", company.name))
        self = self.with_company(company)
        step = int(scenario.step_minutes)
        clock = Clock(scenario.horizon_start, step)
        horizon = clock.up(scenario.horizon_end)
        if horizon <= 0 or scenario.horizon_end - scenario.horizon_start > MAX_HORIZON:
            raise UserError(self.env._("Choose a planning window between one slot and 14 days."))
        selected = scenario.line_ids.workorder_id
        locked = scenario.line_ids.filtered("locked").workorder_id
        operations = self._scope(selected, company)
        operations, running = self._split_running(operations, clock)
        for work in running:
            if work.date_finished <= clock.origin or work.date_start >= clock.moment(horizon):
                raise UserError(self.env._(
                    "%s is running outside the planning window. Move the window, or leave its "
                    "order out.", work.display_name))
        facts = [self._operation(wo, clock, horizon, wo in selected, wo in locked)
                 for wo in operations]
        deadlines = {}
        for production in operations.production_id:
            deadlines[order_key(production)] = self._deadline(production, clock)
        stops = self._stops(scenario, clock, horizon)
        extra = self._extra_time(scenario, clock, horizon)

        centers = self.env["mrp.workcenter"].browse(sorted(
            {cid for fact in facts for cid in fact["centers"]}
            | {stop["center_id"] for stop in stops}))
        windows, blocked = [], []
        for center in centers:
            open_time, taken = self._occupancy(
                center, clock, horizon, operations.leave_id | running.leave_id)
            open_time = self._merge(open_time + [
                [row["start"], row["end"]] for row in extra if row["center"] == center_key(center)])
            taken = sorted(taken + [
                [max(0, clock.down(wo.date_start)), min(horizon, clock.up(wo.date_finished)), "started"]
                for wo in running if wo.workcenter_id == center])
            windows += [[center_key(center), start, end] for start, end in open_time]
            blocked += [[center_key(center), start, end, kind] for start, end, kind in taken]
        staffed = {row[0] for row in windows}
        for fact, workorder in zip(facts, operations, strict=True):
            if fact["original"][0] not in staffed:
                raise UserError(self.env._(
                    "%(center)s has no working time in the planning window, but %(operation)s "
                    "is planned there. Extend the window or check its calendar.",
                    center=workorder.workcenter_id.name, operation=workorder.display_name))
        problem = Problem(
            tuple(Operation(
                fact["key"], fact["order"], Slot(*fact["original"]),
                tuple((center, length) for center, length in fact["durations"] if center in staffed),
                tuple(fact["after"]), fact["release"], bool(fact["fixed"]),
            ) for fact in facts),
            deadlines,
            tuple(Slot(*row) for row in windows),
            tuple(Slot(*row[:3]) for row in blocked if row[0] in staffed) + tuple(
                Slot(stop["center"], stop["start"], stop["end"])
                for stop in stops if stop["center"] in staffed),
            step,
        )
        snapshot = {
            "version": SNAPSHOT_VERSION,
            "company_id": company.id,
            "origin": fields.Datetime.to_string(clock.origin),
            "horizon": horizon,
            "outage": stops[0] if stops else None,
            "stops": stops,
            "extra": extra,
            "problem": problem_to_dict(problem),
            "native": [fact["native"] for fact in facts] + [
                {"workorder": wo.id, "production": wo.production_id.id, "state": wo.state,
                 "running": True} for wo in running],
        }
        # Labels and capture time inform people. They never decide staleness.
        return {
            **snapshot,
            "fingerprint": digest(snapshot),
            "not_before": max(0, clock.up(fields.Datetime.now())),
            "captured_at": fields.Datetime.to_string(fields.Datetime.now()),
            "tz": operations[0].workcenter_id.resource_calendar_id.tz,
            "labels": {
                "centers": {center_key(c): {"id": c.id, "name": c.name} for c in centers},
                "operations": {fact["key"]: fact["label"] for fact in facts},
                "running": {work_key(wo): {"id": wo.id, "name": wo.name,
                                           "order": wo.production_id.name} for wo in running},
                "orders": {order_key(mo): {"id": mo.id, "name": mo.name,
                                           "product": mo.product_id.display_name}
                           for mo in operations.production_id},
                "blocks": blocked,
            },
        }

    # -- scope ----------------------------------------------------------------
    def _scope(self, selected, company):
        """Selected operations plus the other open operations of their orders."""
        if not selected:
            raise UserError(self.env._("Add at least one planned work order."))
        selected.check_access("read")
        productions = selected.production_id
        productions.check_access("read")
        if any(mo.company_id != company for mo in productions):
            raise AccessError(self.env._("All work orders must belong to %s.", company.name))
        closed = selected.filtered(lambda wo: wo.state not in OPEN_STATES)
        if closed:
            raise UserError(self.env._(
                "Remove finished or cancelled work orders: %s.",
                ", ".join(closed.mapped("display_name"))))
        draft = productions.filtered(lambda mo: mo.state == "draft")
        if draft:
            raise UserError(self.env._(
                "Confirm and plan these orders first: %s.", ", ".join(draft.mapped("name"))))
        operations = productions.workorder_ids.filtered(
            lambda wo: wo.state in OPEN_STATES).sorted("id")
        outside = operations.blocked_by_workorder_ids.filtered(
            lambda wo: wo.state in OPEN_STATES) - operations
        if outside:
            raise UserError(self.env._(
                "Dependencies outside the selected orders are not supported: %s.",
                ", ".join(outside.mapped("display_name"))))
        most = max_operations()
        if len(operations) > most:
            raise UserError(self.env._(
                "The selected orders contain %(count)s open work orders. "
                "Compare at most %(most)s at a time.", count=len(operations), most=most))
        return operations

    def _split_running(self, operations, clock):
        """Set aside started work whose real times are off the grid.

        It occupies its station until its expected end, rounded outwards, and holds
        back the next operation of its order. Started work on the grid stays in the
        problem as a fixed operation.
        """
        running = operations.filtered(
            lambda wo: (wo.state == "progress" or wo.time_ids) and wo.leave_id
            and wo.date_start and wo.date_finished
            and None in (clock.exact(wo.date_start), clock.exact(wo.date_finished)))
        rest = operations - running
        if not rest:
            raise UserError(self.env._(
                "All selected work has started, so nothing is left to plan."))
        return rest, running

    def _operation(self, workorder, clock, horizon, is_selected, is_locked):
        name = workorder.display_name
        if not (workorder.date_start and workorder.date_finished and workorder.leave_id):
            raise UserError(self.env._("%s is not planned yet. Plan its order first.", name))
        start, end = clock.exact(workorder.date_start), clock.exact(workorder.date_finished)
        if start is None or end is None:
            raise UserError(self.env._(
                "%(operation)s does not start and end on the %(step)s-minute grid. "
                "Choose a finer grid or adjust its dates.", operation=name, step=clock.step))
        if start < 0 or end > horizon:
            raise UserError(self.env._("%s lies outside the planning window. Extend the window.",
                                       name))
        if float_compare(workorder.duration_expected, end - start, precision_digits=2):
            raise UserError(self.env._(
                "%(operation)s occupies %(slot)s minutes for %(expected)s minutes of work. "
                "Operations that cross a break are not supported.", operation=name,
                slot=end - start, expected=round(workorder.duration_expected, 2)))
        if (workorder.leave_id.date_from, workorder.leave_id.date_to,
                workorder.leave_id.resource_id) != (
                workorder.date_start, workorder.date_finished, workorder.workcenter_id.resource_id):
            raise UserError(self.env._(
                "The calendar booking of %s does not match its dates. Replan its order first.",
                name))
        started = workorder.state == "progress" or bool(workorder.time_ids)
        fixed = ("started" if started else "locked" if is_locked
                 else "unselected" if not is_selected else False)
        durations = [(workorder.workcenter_id, end - start)]
        if not fixed:
            durations += self._alternatives(workorder, clock.step)
        before = workorder.blocked_by_workorder_ids.filtered(lambda wo: wo.state in OPEN_STATES)
        running = self._split_running(before | workorder, clock)[1] - workorder
        release = 0 if started else max(
            [self._release(workorder, clock)] + [clock.up(wo.date_finished) for wo in running])
        production = workorder.production_id
        return {
            "key": work_key(workorder),
            "order": order_key(production),
            "original": [center_key(workorder.workcenter_id), start, end],
            "centers": [center.id for center, _ in durations],
            "durations": [(center_key(center), length) for center, length in durations],
            "after": [work_key(wo) for wo in (before - running).sorted("id")],
            "release": release,
            "fixed": fixed,
            "native": {
                "workorder": workorder.id, "production": production.id,
                "state": workorder.state, "order_state": production.state,
                "quantity": production.product_qty, "produced": workorder.qty_produced,
                "producing": production.qty_producing, "booking": workorder.leave_id.id,
                "time_logs": workorder.time_ids.sorted("id").ids, "fixed": fixed,
                "duration": workorder.duration_expected,
            },
            "label": {"id": workorder.id, "name": workorder.name, "fixed": fixed,
                      "order": order_key(production)},
        }

    def _alternatives(self, workorder, step):
        """Eligible stations whose native duration is unambiguous and on the grid."""
        operation = workorder.operation_id
        centers = workorder.workcenter_id.alternative_workcenter_ids.filtered("active")
        if operation.rescue_policy == "listed":
            centers &= operation.rescue_center_ids
        result = []
        for center in centers.sorted("id"):
            predicted = workorder._get_duration_expected(alternative_workcenter=center)
            # Odoo recomputes from the routing when the station is written. A manual
            # duration makes both values differ, so that station is not proposed.
            capacity, setup, cleanup = center._get_capacity(
                workorder.product_id, workorder.product_uom_id,
                workorder.production_bom_id.product_qty or 1)
            if operation:
                cycles = -(-(workorder.qty_producing or workorder.qty_production) // capacity)
                stored = (setup + cleanup
                          + cycles * operation.time_cycle * 100.0 / center.time_efficiency)
            else:
                stored = predicted
            minutes = round(predicted)
            if (float_compare(predicted, stored, precision_digits=2) == 0
                    and float_compare(predicted, minutes, precision_digits=2) == 0
                    and minutes > 0 and minutes % step == 0):
                result.append((center, minutes))
        return result

    # -- time and materials -----------------------------------------------------
    def _deadline(self, production, clock):
        if not production.date_deadline:
            raise UserError(self.env._(
                "%s has no deadline. Set the promised date on the order.", production.name))
        minutes = (production.date_deadline - clock.origin).total_seconds() / 60
        if minutes < 0 or minutes != int(minutes):
            raise UserError(self.env._(
                "The deadline of %s must be a whole minute inside or after the planning window.",
                production.name))
        return int(minutes)

    def _release(self, workorder, clock):
        """First grid slot at which every component is reserved, in stock or due in."""
        production = workorder.production_id
        moves = production.move_raw_ids.filtered(
            lambda move: move.state not in ("done", "cancel") and move.product_uom_qty > 0
            and (move.workorder_id == workorder
                 or (not move.workorder_id and not workorder.blocked_by_workorder_ids)))
        moves.invalidate_recordset(["forecast_availability", "forecast_expected_date"])
        release = 0
        for move in moves:
            if move.state == "draft":
                raise UserError(self.env._(
                    "A component of %s is still a draft. Confirm the order.", production.name))
            if move.state == "assigned" or not move.product_id.is_storable:
                continue
            if float_compare(move.forecast_availability, move.product_qty,
                             precision_rounding=move.product_id.uom_id.rounding) < 0:
                raise UserError(self.env._(
                    "%(product)s for %(order)s has no dated supply for the required quantity. "
                    "Confirm its receipt or remove the order.",
                    product=move.product_id.display_name, order=production.name))
            if move.forecast_expected_date:
                release = max(release, clock.up(move.forecast_expected_date))
        return max(release, 0)

    def _occupancy(self, center, clock, horizon, own_bookings):
        """Working time and foreign bookings of one station, clipped to the window."""
        calendar = center.resource_calendar_id
        if not calendar or calendar.flexible_hours:
            raise UserError(self.env._("%s needs a fixed working calendar.", center.name))
        calendar, resource = calendar.sudo(), center.sudo().resource_id
        zone = timezone(calendar.tz)
        begin = UTC.localize(clock.origin)
        finish = UTC.localize(clock.moment(horizon))
        work = calendar._attendance_intervals_batch(
            begin, finish, resources=resource, tz=zone)[resource.id]
        open_time = []
        for start, end, _records in work:
            first, last = clock.up(naive(start)), clock.down(naive(end))
            if open_time and first <= open_time[-1][1]:
                open_time[-1][1] = max(last, open_time[-1][1])
            elif last > first:
                open_time.append([first, last])
        taken = calendar._leave_intervals_batch(
            begin, finish, resources=resource, tz=zone,
            domain=[("time_type", "in", ("leave", "other")), ("id", "not in", own_bookings.ids)],
        )[resource.id]
        busy = sorted({(max(0, clock.down(naive(start))), min(horizon, clock.up(naive(end))),
                        "off" if records[:1].time_type == "leave" else "booked")
                       for start, end, records in taken if end > start})
        return open_time, [list(row) for row in busy if row[1] > row[0]]

    @staticmethod
    def _merge(intervals):
        merged = []
        for start, end in sorted(intervals):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(end, merged[-1][1])
            else:
                merged.append([start, end])
        return merged

    def _stops(self, scenario, clock, horizon):
        """All stations that are unavailable in this scenario, the main one first."""
        rows = [(scenario.workcenter_id, scenario.outage_start, scenario.outage_end)]
        rows += [(period.workcenter_id, period.date_start, period.date_end)
                 for period in scenario.period_ids.sorted("id") if period.kind == "stop"]
        return [self._outage(scenario, clock, horizon, *row) for row in rows if row[0]]

    def _extra_time(self, scenario, clock, horizon):
        """Assumed extra working time. It makes the comparison a what-if."""
        rows = []
        for period in scenario.period_ids.sorted("id").filtered(lambda row: row.kind == "extra"):
            start = max(0, clock.up(period.date_start))
            end = min(horizon, clock.down(period.date_end))
            if end <= start:
                raise UserError(self.env._(
                    "The extra time of %s lies outside the planning window.",
                    period.workcenter_id.name))
            rows.append({"center": center_key(period.workcenter_id), "start": start, "end": end})
        return rows

    def _outage(self, scenario, clock, horizon, center, first, last):
        """The simulated stop, plus any native time off that already covers it."""
        if center.company_id and center.company_id != scenario.company_id:
            raise AccessError(self.env._("%s belongs to another company.", center.name))
        start, end = max(0, clock.down(first)), min(horizon, clock.up(last))
        if end <= start:
            raise UserError(self.env._("The outage lies outside the planning window."))
        existing = self._native_outage(center, first, last)
        covering = existing.filtered(lambda off: off.date_from <= first and off.date_to >= last)
        if existing and not covering:
            raise UserError(self.env._(
                "%s already has time off for part of this outage. "
                "Use the same start and end as that record.", center.name))
        return {
            "center": center_key(center), "center_id": center.id, "start": start, "end": end,
            "from": fields.Datetime.to_string(first), "to": fields.Datetime.to_string(last),
            "covered_by": covering.sorted("id").ids[:1],
        }

    def _native_outage(self, center, first, last):
        return self.env["resource.calendar.leaves"].sudo().search([
            ("resource_id", "=", center.sudo().resource_id.id), ("time_type", "=", "leave"),
            ("date_from", "<", last), ("date_to", ">", first)])
