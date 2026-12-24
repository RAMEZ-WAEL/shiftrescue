"""S02: the read-only impact scan and its way into a recovery."""
from datetime import timedelta

from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, tagged

from .common import RescueCase


@tagged("post_install", "-at_install")
class TestWizard(RescueCase):
    def wizard(self, user, works, center="a", start="09:00", end="10:30"):
        model = self.env["shift.rescue.impact"].with_user(user).with_context(
            active_model="mrp.workorder", active_ids=works.ids)
        form = Form(model)
        form.center_id = self.centers[center]
        form.starts_at, form.ends_at = self.at(start), self.at(end)
        return form.save()

    def all_work(self):
        return self.env["mrp.workorder"].union(*self.work.values())

    def test_scan_reports_and_changes_nothing(self):
        before = self.native_state()
        wizard = self.wizard(self.operator, self.all_work())
        action = wizard.action_assess()
        self.assertEqual(action["res_id"], wizard.id)
        self.assertIn("Direct overlaps (1) — NB/102 - Bind", wizard.summary)
        self.assertIn("Downstream at risk (1) — NB/102 - Pack", wizard.summary)
        self.assertEqual(self.native_state(), before)

    def test_binding_is_available_on_work_orders(self):
        bindings = self.env["ir.actions.actions"].with_user(self.planner).get_bindings(
            "mrp.workorder")["action"]
        names = {row["name"] for row in bindings}
        self.assertIn("ShiftRescue · Outage impact", names)
        self.assertIn("Plan a recovery", names)
        plain = self.env["ir.actions.actions"].with_user(self.operator).get_bindings(
            "mrp.workorder")["action"]
        self.assertNotIn("Plan a recovery", {row["name"] for row in plain})

    def test_wizard_requires_manufacturing(self):
        with self.assertRaises(AccessError):
            self.wizard(self.viewer, self.all_work())

    def test_reversed_outage_is_refused(self):
        with self.assertRaisesRegex(UserError, "after it starts"):
            self.wizard(self.operator, self.all_work(), start="10:30", end="09:00").action_assess()

    def test_continue_to_recovery(self):
        wizard = self.wizard(self.planner, self.all_work())
        wizard.action_assess()
        action = wizard.action_plan_recovery()
        self.assertEqual(action["tag"], "shift_rescue.workspace")
        scenario = self.env["shift.rescue.scenario"].browse(action["params"]["scenario_id"])
        self.assertEqual(scenario.workcenter_id, self.centers["a"])
        self.assertEqual(len(scenario.line_ids), 6)
        # The default window is the local working day of the selection.
        self.assertEqual(scenario.horizon_start, self.at("08:00"))
        self.assertEqual(scenario.horizon_end, self.at("00:00") + timedelta(days=1))
        with self.assertRaises(AccessError):
            self.wizard(self.operator, self.all_work()).action_plan_recovery()
