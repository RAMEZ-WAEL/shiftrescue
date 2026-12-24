"""Read-only impact assessment for the user's selected Odoo work orders."""
from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError

from .engine.impact import dependent_risks


class ShiftRescueImpact(models.TransientModel):
    _name = "shift.rescue.impact"
    _description = "ShiftRescue outage impact assessment"

    workorder_ids = fields.Many2many("mrp.workorder", string="Work orders", required=True)
    center_id = fields.Many2one("mrp.workcenter", string="Unavailable work center", required=True)
    starts_at = fields.Datetime(string="Outage starts", required=True)
    ends_at = fields.Datetime(string="Outage ends", required=True)
    summary = fields.Text(string="Exposure within selection", readonly=True)

    @api.model
    def default_get(self, names):
        vals = super().default_get(names)
        if "workorder_ids" in names and self.env.context.get("active_model") == "mrp.workorder":
            ids = self.env.context.get("active_ids") or []
            if len(ids) > 128:
                raise UserError(self.env._("Select at most 128 work orders for an impact scan."))
            selected = self.env["mrp.workorder"].browse(ids)
            selected.check_access("read")
            vals["workorder_ids"] = [Command.set(selected.ids)]
        return vals

    def action_assess(self):
        self.ensure_one()
        self.check_access("write")
        if not self.env.user.has_group("mrp.group_mrp_user"):
            raise AccessError(self.env._("Manufacturing access is required."))
        if self.ends_at <= self.starts_at:
            raise UserError(self.env._("The outage must end after it starts."))
        selected = self.workorder_ids
        if not 1 <= len(selected) <= 128:
            raise UserError(self.env._("Select between 1 and 128 work orders."))
        selected.check_access("read")
        self.center_id.check_access("read")
        if (any(wo.company_id != self.env.company for wo in selected)
                or (self.center_id.company_id and self.center_id.company_id != self.env.company)):
            raise AccessError(self.env._("Choose records from the current company only."))
        active = selected.filtered(lambda wo: wo.state not in ("done", "cancel"))
        dated = active.filtered(lambda wo: wo.date_start and wo.date_finished)
        hits = dated.filtered(lambda wo: wo.workcenter_id == self.center_id
                             and wo.date_start < self.ends_at and wo.date_finished > self.starts_at)
        risks = dependent_risks({wo.id: wo.blocked_by_workorder_ids.ids for wo in active}, hits.ids)
        downstream = active.filtered(lambda wo: wo.id in risks)
        running = hits.filtered(lambda wo: wo.state == "progress")

        def describe(rows):
            return ", ".join(wo.display_name for wo in rows) or self.env._("None")

        self.summary = "\n".join([
            self.env._("Direct overlaps (%s)", len(hits)) + " — " + describe(hits),
            self.env._("Downstream at risk (%s)", len(downstream)) + " — " + describe(downstream),
            self.env._("In progress, manual review (%s)", len(running)) + " — " + describe(running),
            self.env._("Undated active operations (%s)", len(active - dated)),
            self.env._("Finished or cancelled operations excluded (%s)", len(selected - active)),
            self.env._("Only selected work orders were assessed. Existing schedules are unchanged."),
        ])
        return {
            "name": self.env._("Outage impact"),
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_plan_recovery(self):
        """Continue from the read-only scan to a draft recovery scenario."""
        self.ensure_one()
        self.check_access("read")
        active = self.workorder_ids.filtered(lambda wo: wo.state not in ("done", "cancel"))
        return active.action_rescue_plan({
            "workcenter_id": self.center_id.id,
            "outage_start": self.starts_at, "outage_end": self.ends_at})
