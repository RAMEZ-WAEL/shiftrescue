"""Write an approved plan through supported Odoo methods and prove the result."""
from contextlib import contextmanager

from odoo import api, fields, models
from odoo.exceptions import ConcurrencyError, UserError
from odoo.tools import float_compare

from ..engine import check_plan
from ..engine.codec import plan_from_dict, problem_from_dict
from ..engine.planner import _conflict
from .adapter import Clock, center_key, stops_of, work_key


class ShiftRescueNative(models.AbstractModel):
    _name = "shift.rescue.native"
    _description = "ShiftRescue native schedule writer"

    @api.model
    def _lock(self, snapshot):
        """Serialize against other applies and edits of the same native rows."""
        labels = snapshot["labels"]
        self.env["shift.rescue.guard"].sudo()._claim(
            [row["id"] for row in labels["centers"].values()])
        productions = self.env["mrp.production"].browse(
            sorted(row["id"] for row in labels["orders"].values()))
        workorders = self.env["mrp.workorder"].browse(
            sorted(row["id"] for row in labels["operations"].values())).exists()
        productions.exists().lock_for_update(allow_referencing=True)
        workorders.lock_for_update(allow_referencing=True)
        workorders.leave_id.sorted("id").lock_for_update(allow_referencing=True)

    @contextmanager
    def _committed(self):
        """The same user in a new transaction, which sees everything committed so far."""
        with self.env.registry.cursor() as cr:
            yield self.env(cr=cr)
            cr.rollback()

    @api.model
    def _current_view(self, scenario):
        """Capture the inputs. Restart the request if its view of them is out of date.

        Call this while holding the guard. From here on, no booking, time off or
        calendar change of these stations can commit before this transaction ends.
        """
        mine = scenario._capture_or_reason()
        with self._committed() as fresh:
            if scenario.with_env(fresh)._capture_or_reason()[1] != mine[1]:
                raise ConcurrencyError(self.env._("The schedule changed during this request."))
        return mine

    @api.model
    def _apply(self, scenario, snapshot, plan_data):
        """Move the changed work orders. The caller owns the savepoint."""
        clock = Clock(fields.Datetime.to_datetime(snapshot["origin"]),
                      snapshot["problem"]["step"])
        plan = plan_from_dict(plan_data)
        problem = problem_from_dict(snapshot["problem"])
        centers = {key: row["id"] for key, row in snapshot["labels"]["centers"].items()}
        works = {key: row["id"] for key, row in snapshot["labels"]["operations"].items()}
        workorders = self.env["mrp.workorder"].browse(works.values())
        by_id = {workorder.id: workorder for workorder in workorders}  # Keeps the prefetch.
        before = self._evidence(workorders)
        moved = self.env["mrp.workorder"]
        for op in problem.operations:
            slot = plan[op.key]
            if slot != op.original:
                workorder = by_id[works[op.key]]
                self._move(workorder, centers[slot.center], clock.moment(slot.start),
                           clock.moment(slot.end), slot.end - slot.start)
                moved |= workorder
        self._align_orders(moved.production_id)
        bookings = self._register_stops(scenario, snapshot)
        self.env.flush_all()
        self.env.invalidate_all()
        self._verify(scenario, snapshot, plan, clock, before)
        return self._result(problem, plan, works, before, bookings)

    def _move(self, workorder, center_id, start, end, minutes):
        if workorder.state not in ("blocked", "ready"):
            raise UserError(self.env._("%s can no longer be moved.", workorder.display_name))
        values = {"date_start": start, "date_finished": end, "duration_expected": minutes}
        if workorder.workcenter_id.id != center_id:
            values["workcenter_id"] = center_id
        workorder.write(values)

    def _align_orders(self, productions):
        """Odoo follows the first and last work order by sequence. Cover the rest."""
        for production in productions:
            planned = production.workorder_ids.filtered(
                lambda wo: wo.state != "cancel" and wo.date_start and wo.date_finished)
            start, end = min(planned.mapped("date_start")), max(planned.mapped("date_finished"))
            if (production.date_start, production.date_finished) != (start, end):
                production.with_context(force_date=True).write(
                    {"date_start": start, "date_finished": end})

    def _register_stops(self, scenario, snapshot):
        """Keep each stop effective in Odoo, unless time off already covers it."""
        bookings = self.env["resource.calendar.leaves"]
        for stop in stops_of(snapshot):
            bookings += self._register_stop(scenario, stop)
        return bookings

    def _register_stop(self, scenario, outage):
        center = self.env["mrp.workcenter"].browse(outage["center_id"])
        first = fields.Datetime.to_datetime(outage["from"])
        last = fields.Datetime.to_datetime(outage["to"])
        existing = self.env["shift.rescue.adapter"]._native_outage(center, first, last)
        if existing:
            return existing[:1]
        return self.env["resource.calendar.leaves"].create({
            "name": self.env._("Outage, %s", scenario.name),
            "resource_id": center.resource_id.id,
            "calendar_id": center.resource_calendar_id.id,
            "date_from": first, "date_to": last, "time_type": "leave"})

    # -- postconditions ---------------------------------------------------------
    def _evidence(self, workorders):
        """Native facts that a reschedule must leave exactly as they were."""
        productions = workorders.production_id
        moves = productions.move_raw_ids | productions.move_finished_ids
        quants = self.env["stock.quant"].sudo().search(
            [("product_id", "in", moves.product_id.ids)], order="id")
        return {
            "orders": {mo.id: [mo.state, mo.product_qty, mo.qty_producing, mo.reservation_state,
                               fields.Datetime.to_string(mo.date_deadline)] for mo in productions},
            "moves": {move.id: [move.state, move.product_uom_qty, move.quantity, move.picked,
                                move.location_id.id, move.location_dest_id.id] for move in moves},
            "reservations": {line.id: [line.quantity, line.location_id.id, line.lot_id.id]
                             for line in moves.move_line_ids},
            "stock": {quant.id: [quant.quantity, quant.reserved_quantity] for quant in quants},
            "work": {wo.id: [wo.state, wo.qty_produced, wo.leave_id.id, wo.time_ids.ids,
                             wo.blocked_by_workorder_ids.sorted("id").ids] for wo in workorders},
        }

    def _verify(self, scenario, snapshot, plan, clock, before):
        def reject(text):
            raise UserError(self.env._("Native check failed, nothing was applied. %s", text))

        works = {key: row["id"] for key, row in snapshot["labels"]["operations"].items()}
        workorders = self.env["mrp.workorder"].browse(works.values())
        if self._evidence(workorders) != before:
            reject(self.env._("Quantities, reservations or progress changed."))
        by_id = {workorder.id: workorder for workorder in workorders}
        for key, slot in plan.items():
            workorder = by_id[works[key]]
            start, end = clock.moment(slot.start), clock.moment(slot.end)
            booking = workorder.leave_id
            center = workorder.workcenter_id
            if ((workorder.date_start, workorder.date_finished) != (start, end)
                    or center_key(center) != slot.center
                    or float_compare(workorder.duration_expected, slot.end - slot.start,
                                     precision_digits=2)
                    or (booking.date_from, booking.date_to) != (start, end)
                    or booking.resource_id != center.resource_id
                    or booking.calendar_id != center.resource_calendar_id
                    or booking.time_type != "other"):
                reject(self.env._("%s was not stored as planned.", workorder.display_name))
        for production in workorders.production_id:
            planned = production.workorder_ids.filtered("date_start")
            if (production.date_start != min(planned.mapped("date_start"))
                    or production.date_finished != max(planned.mapped("date_finished"))):
                reject(self.env._("%s does not span its work orders.", production.name))
        # Read the stored schedule back as a new problem. It must hold with no changes.
        after = self.env["shift.rescue.adapter"]._capture(scenario)
        fresh = problem_from_dict(after["problem"])
        try:
            check_plan(fresh, {op.key: op.original for op in fresh.operations}, 0)
        except ValueError as error:
            reject(str(error))
        old = problem_from_dict(snapshot["problem"])
        stops = {(stop["center"], stop["start"], stop["end"]) for stop in stops_of(snapshot)}
        mine = [s for s in old.blocked if (s.center, s.start, s.end) not in stops]
        theirs = [s for s in fresh.blocked if (s.center, s.start, s.end) not in stops]
        if sorted(mine) != sorted(theirs):
            reject(self.env._("Another booking changed."))
        stopped = {center for center, _start, _end in stops}
        if any(_conflict(plan[op.key], s) for op in fresh.operations for s in fresh.blocked
               if s.center in stopped):
            reject(self.env._("The outage is not protected."))

    def _result(self, problem, plan, works, before, bookings):
        """Original and re-read final slots with native ids, for the audit trail."""
        def slot(center, start, end):
            return {"center_id": center.id, "center": center.name,
                    "start": fields.Datetime.to_string(start), "end": fields.Datetime.to_string(end)}

        workorders = self.env["mrp.workorder"].browse(works.values())
        moved = {op.key for op in problem.operations if plan[op.key] != op.original}
        return {
            "operations": [{
                "key": work_key(wo), "workorder_id": wo.id, "production_id": wo.production_id.id,
                "booking_id": wo.leave_id.id, "final": slot(wo.workcenter_id, wo.date_start,
                                                            wo.date_finished),
                "moved": work_key(wo) in moved,
            } for wo in workorders],
            "orders": [{"production_id": mo.id, "start": fields.Datetime.to_string(mo.date_start),
                        "end": fields.Datetime.to_string(mo.date_finished),
                        "due": fields.Datetime.to_string(mo.date_deadline)}
                       for mo in workorders.production_id],
            "unchanged": {name: len(rows) for name, rows in before.items()},
            "outage_booking_id": bookings[:1].id or False,
            "outage_booking_ids": bookings.ids,
        }

    # -- after the apply --------------------------------------------------------
    @api.model
    def _conflicts(self, result):
        """What happened to an applied plan since. Odoo allows later overlaps."""
        rows = {row["workorder_id"]: row["final"] for row in result["operations"]}
        works = self.env["mrp.workorder"].browse(rows).exists().filtered(
            lambda wo: wo.state in ("blocked", "ready") and wo.leave_id)
        found = []
        for work in works:
            final = rows[work.id]
            if (work.workcenter_id.id, fields.Datetime.to_string(work.date_start),
                    fields.Datetime.to_string(work.date_finished)) != (
                    final["center_id"], final["start"], final["end"]):
                found.append(self.env._("%s was rescheduled in Odoo.", work.display_name))
        if works:
            self.env["resource.calendar.leaves"].flush_model()
            self.env.cr.execute("""
                SELECT w.id, bool_or(other.time_type = 'leave')
                  FROM mrp_workorder w
                  JOIN resource_calendar_leaves mine ON mine.id = w.leave_id
                  JOIN resource_calendar_leaves other
                    ON other.resource_id = mine.resource_id AND other.id != mine.id
                   AND other.date_from < mine.date_to AND other.date_to > mine.date_from
                 WHERE w.id = ANY(%s) GROUP BY w.id ORDER BY w.id""", [works.ids])
            for work_id, is_off in self.env.cr.fetchall():
                name = works.browse(work_id).display_name
                found.append(self.env._("The station is unavailable during %s.", name) if is_off
                             else self.env._("Another booking overlaps %s.", name))
        return found
