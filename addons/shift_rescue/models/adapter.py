"""Read native manufacturing records into an engine problem. Never writes them.

Work orders, dates and materials are read with the acting user's rights. Only
occupied time is read with elevated rights, because a shared work center can
hold bookings of a company the user cannot see. Those bookings carry no name.
"""
from datetime import timedelta
import hashlib
import json

from pytz import UTC, timezone

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare

from ..engine import Operation, Problem, Slot
from ..engine.codec import problem_to_dict

SNAPSHOT_VERSION = 1
MAX_HORIZON = timedelta(days=14)
EPOCH = fields.Datetime.to_datetime("2000-01-01 00:00:00")
OPEN_STATES = ("blocked", "ready", "progress")


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(canonical(data).encode()).hexdigest()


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
        facts = [self._operation(wo, clock, horizon, wo in selected, wo in locked)
                 for wo in operations]
        deadlines = {}
        for production in operations.production_id:
            deadlines[order_key(production)] = self._deadline(production, clock)
        outage = self._outage(scenario, clock, horizon)

        centers = self.env["mrp.workcenter"].browse(sorted(
            {cid for fact in facts for cid in fact["centers"]}
            | ({scenario.workcenter_id.id} if outage else set())))
        windows, blocked = [], []
        for center in centers:
            open_time, taken = self._occupancy(center, clock, horizon, operations.leave_id)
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
            tuple(Slot(*row[:3]) for row in blocked if row[0] in staffed) + (
                (Slot(center_key(scenario.workcenter_id), outage["start"], outage["end"]),)
                if outage and center_key(scenario.workcenter_id) in staffed else ()),
            step,
        )
        snapshot = {
            "version": SNAPSHOT_VERSION,
            "company_id": company.id,
            "origin": fields.Datetime.to_string(clock.origin),
            "horizon": horizon,
            "outage": outage,
            "problem": problem_to_dict(problem),
            "native": [fact["native"] for fact in facts],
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
        if len(operations) > 32:
            raise UserError(self.env._(
                "The selected orders contain %s open work orders. Compare at most 32 at a time.",
                len(operations)))
        return operations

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
        release = 0 if started else self._release(workorder, clock)
        production = workorder.production_id
        return {
            "key": work_key(workorder),
            "order": order_key(production),
            "original": [center_key(workorder.workcenter_id), start, end],
            "centers": [center.id for center, _ in durations],
            "durations": [(center_key(center), length) for center, length in durations],
            "after": [work_key(wo) for wo in workorder.blocked_by_workorder_ids.sorted("id")
                      if wo.state in OPEN_STATES],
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

    def _outage(self, scenario, clock, horizon):
        """The simulated stop, plus any native time off that already covers it."""
        center = scenario.workcenter_id
        if not center:
            return None
        if center.company_id and center.company_id != scenario.company_id:
            raise AccessError(self.env._("%s belongs to another company.", center.name))
        first, last = scenario.outage_start, scenario.outage_end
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
