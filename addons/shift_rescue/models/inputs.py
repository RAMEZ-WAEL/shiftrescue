"""The inputs a planner adds to a scenario: selected work orders and periods."""
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .run import is_internal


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


class ShiftRescuePeriod(models.Model):
    """More stations that stop, and extra working time to try out."""
    _name = "shift.rescue.period"
    _description = "ShiftRescue stop or assumption"
    _order = "scenario_id, id"
    _check_company_auto = True

    scenario_id = fields.Many2one(
        "shift.rescue.scenario", required=True, index=True, ondelete="cascade")
    company_id = fields.Many2one(related="scenario_id.company_id", store=True, index=True)
    kind = fields.Selection([
        ("stop", "Also unavailable"), ("extra", "What if it worked extra time")],
        required=True, default="stop")
    workcenter_id = fields.Many2one(
        "mrp.workcenter", "Work center", required=True, check_company=True, ondelete="cascade")
    date_start = fields.Datetime("From", required=True)
    date_end = fields.Datetime("Until", required=True)

    _period_order = models.Constraint("CHECK (date_end > date_start)", "A period must end after it starts.")

    @api.constrains("kind", "workcenter_id", "date_start", "date_end")
    def _check_overlap(self):
        for scenario in self.scenario_id:
            stops = [(scenario.workcenter_id, scenario.outage_start, scenario.outage_end)] + [
                (row.workcenter_id, row.date_start, row.date_end)
                for row in scenario.period_ids if row.kind == "stop"]
            for index, (center, start, end) in enumerate(stops):
                if center and any(other == center and first < end and start < last
                                  for other, first, last in stops[index + 1:]):
                    raise ValidationError(self.env._(
                        "Two stops of %s overlap. Enter them as one.", center.name))

    @api.model_create_multi
    def create(self, vals_list):
        periods = super().create(vals_list)
        if not is_internal(self):
            periods._guard()
        return periods

    def write(self, vals):
        if not is_internal(self):
            if set(vals) - {"kind", "workcenter_id", "date_start", "date_end"}:
                raise AccessError(self.env._("Only the station, the kind and the times can be edited."))
            self._guard()
        return super().write(vals)

    def unlink(self):
        if not is_internal(self):
            self._guard()
        return super().unlink()

    def _guard(self):
        self.scenario_id._assert_editable()
        self.scenario_id._inputs_changed()
