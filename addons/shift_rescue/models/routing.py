"""Operation-specific limits on which stations may take over an operation."""
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class MrpRoutingWorkcenter(models.Model):
    _inherit = "mrp.routing.workcenter"

    rescue_policy = fields.Selection([
        ("native", "All alternatives of the work center"),
        ("listed", "Only the listed work centers"),
    ], string="Recovery stations", default="native", required=True,
        help="Which work centers ShiftRescue may propose besides the planned one.")
    rescue_center_ids = fields.Many2many(
        "mrp.workcenter", "shift_rescue_operation_center_rel", "operation_id", "center_id",
        string="Allowed recovery stations", check_company=True,
        help="Each one must also be an alternative of the operation's work center.")

    @api.constrains("rescue_policy", "rescue_center_ids", "workcenter_id")
    def _check_rescue_centers(self):
        for operation in self.filtered(lambda op: op.rescue_policy == "listed"):
            unknown = (operation.rescue_center_ids - operation.workcenter_id
                       - operation.workcenter_id.alternative_workcenter_ids)
            if unknown:
                raise ValidationError(self.env._(
                    "%(centers)s must first be set as an alternative of %(center)s.",
                    centers=", ".join(unknown.mapped("name")),
                    center=operation.workcenter_id.name))
