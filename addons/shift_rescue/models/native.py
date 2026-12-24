"""Write an approved plan through supported Odoo methods and prove the result."""
from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

from ..engine import check_plan
from ..engine.codec import plan_from_dict, problem_from_dict
from ..engine.planner import _conflict
from .adapter import Clock, center_key, work_key


class ShiftRescueGuard(models.Model):
    """One row per work center. Every apply updates it.

    PostgreSQL runs Odoo transactions at REPEATABLE READ. Updating this row
    makes a second apply that read older data fail and restart from fresh data.
    A lock alone would not, because locking leaves no version behind.
    """
    _name = "shift.rescue.guard"
    _description = "ShiftRescue work center guard"

    workcenter_id = fields.Many2one("mrp.workcenter", required=True, ondelete="cascade")
    revision = fields.Integer(default=0, required=True)

    _center_unique = models.Constraint("unique(workcenter_id)", "One guard per work center.")

    @api.model
    def _claim(self, center_ids):
        """Take the rows in id order, so overlapping plans cannot deadlock."""
        for center_id in sorted(center_ids):
            # An upsert is needed: two first-time claims must collide on the key.
            self.env.cr.execute("""
                INSERT INTO shift_rescue_guard (workcenter_id, revision) VALUES (%s, 1)
                ON CONFLICT (workcenter_id)
                DO UPDATE SET revision = shift_rescue_guard.revision + 1
            """, (center_id,))
        self.invalidate_model()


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
        before = self._evidence(workorders)
        moved = self.env["mrp.workorder"]
        for op in problem.operations:
            slot = plan[op.key]
            if slot != op.original:
                workorder = workorders.browse(works[op.key])
                self._move(workorder, centers[slot.center], clock.moment(slot.start),
                           clock.moment(slot.end), slot.end - slot.start)
                moved |= workorder
        self._align_orders(moved.production_id)
        booking = self._register_outage(scenario, snapshot)
        self.env.flush_all()
        self.env.invalidate_all()
        self._verify(scenario, snapshot, plan, clock, before)
        return self._result(problem, plan, works, before, booking)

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

    def _register_outage(self, scenario, snapshot):
        """Keep the stop effective in Odoo, unless time off already covers it."""
        outage = snapshot["outage"]
        if not outage:
            return self.env["resource.calendar.leaves"]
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
        for key, slot in plan.items():
            workorder = workorders.browse(works[key])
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
        stop = snapshot["outage"]
        mine = [s for s in old.blocked if not (stop and (s.center, s.start, s.end) == (
            stop["center"], stop["start"], stop["end"]))]
        theirs = [s for s in fresh.blocked if not (stop and (s.center, s.start, s.end) == (
            stop["center"], stop["start"], stop["end"]))]
        if sorted(mine) != sorted(theirs):
            reject(self.env._("Another booking changed."))
        if stop and any(_conflict(plan[op.key], s) for op in fresh.operations for s in fresh.blocked
                        if s.center == stop["center"]):
            reject(self.env._("The outage is not protected."))

    def _result(self, problem, plan, works, before, booking):
        """Original and re-read final slots with native ids, for the audit trail."""
        def slot(center, start, end):
            return {"center_id": center.id, "center": center.name,
                    "start": fields.Datetime.to_string(start), "end": fields.Datetime.to_string(end)}

        workorders = self.env["mrp.workorder"].browse(works.values())
        return {
            "operations": [{
                "key": work_key(wo), "workorder_id": wo.id, "production_id": wo.production_id.id,
                "booking_id": wo.leave_id.id, "final": slot(wo.workcenter_id, wo.date_start,
                                                            wo.date_finished),
                "moved": any(op.key == work_key(wo) and plan[op.key] != op.original
                             for op in problem.operations),
            } for wo in workorders],
            "orders": [{"production_id": mo.id, "start": fields.Datetime.to_string(mo.date_start),
                        "end": fields.Datetime.to_string(mo.date_finished),
                        "due": fields.Datetime.to_string(mo.date_deadline)}
                       for mo in workorders.production_id],
            "unchanged": {name: len(rows) for name, rows in before.items()},
            "outage_booking_id": booking.id or False,
        }
