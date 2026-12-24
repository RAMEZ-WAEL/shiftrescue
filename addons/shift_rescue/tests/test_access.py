"""S08: roles, direct writes, companies and restricted reads."""
from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.service.model import call_kw
from odoo.tests import new_test_user, tagged

from odoo.addons.shift_rescue.reference import ReferenceCase

from .common import RescueCase

PRIVATE = ("shift.rescue.scenario", "shift.rescue.run", "shift.rescue.candidate",
           "shift.rescue.event", "shift.rescue.line")


@tagged("post_install", "-at_install")
class TestAccess(RescueCase):
    def rpc(self, user, model, method, args, **kwargs):
        """The path a browser request takes, including private-method checks."""
        env = self.env(user=user)
        return call_kw(env[model], method, args, kwargs)

    def test_ordinary_manufacturing_user_sees_nothing(self):
        scenario = self.scenario()
        for model in PRIVATE:
            with self.subTest(model=model), self.assertRaises(AccessError):
                self.env[model].with_user(self.operator).search([])
        with self.assertRaises(AccessError):
            scenario.with_user(self.operator).get_workspace()
        with self.assertRaises(AccessError):
            self.work["102-B"].with_user(self.operator).action_rescue_plan()

    def test_viewer_reads_and_cannot_act(self):
        scenario = self.scenario()
        run = self.simulate(scenario)
        view = scenario.with_user(self.viewer)
        data = view.get_workspace()
        self.assertEqual(len(data["run"]["operations"]), 6)
        self.assertFalse(any(data["permissions"].values()))
        candidate = self.option(run, 3)
        for call in (lambda: view.action_simulate(), lambda: view.action_submit(candidate.id),
                     lambda: view.action_approve(candidate.digest), lambda: view.action_reject("x"),
                     lambda: view.action_apply(), lambda: view.action_revise(),
                     lambda: view.write({"reason": "x"}), lambda: view.copy(),
                     lambda: view.line_ids.write({"locked": True})):
            with self.assertRaises(AccessError):
                call()

    def test_planner_cannot_decide(self):
        scenario = self.scenario()
        candidate = self.option(self.simulate(scenario), 3)
        scenario.action_submit(candidate.id)
        for call in (lambda: scenario.action_approve(candidate.digest), scenario.action_apply,
                     lambda: scenario.action_reject("x")):
            with self.assertRaises(AccessError):
                call()

    def test_combined_roles_cannot_approve_their_own_plan(self):
        both = new_test_user(self.env, "t_both",
                             "shift_rescue.group_planner,shift_rescue.group_supervisor")
        scenario = self.scenario(user=both)
        candidate = self.option(self.simulate(scenario), 3)
        scenario.action_submit(candidate.id)
        with self.assertRaisesRegex(AccessError, "someone other"):
            scenario.action_approve(candidate.digest)
        self.assertEqual(scenario.state, "submitted")

    def test_supervisor_cannot_plan(self):
        scenario = self.scenario().with_user(self.supervisor)
        with self.assertRaises(AccessError):
            scenario.action_simulate()
        with self.assertRaises(AccessError):
            scenario.write({"reason": "x"})
        with self.assertRaises(AccessError):
            self.scenario(user=self.supervisor)

    def test_lifecycle_fields_are_protected_on_write_and_create(self):
        scenario = self.scenario()
        for values in ({"state": "approved"}, {"approved_by_id": self.planner.id},
                       {"result": {}}, {"company_id": self.env.company.id}, {"name": "SR/1"}):
            with self.subTest(values=values), self.assertRaises(AccessError):
                self.rpc(self.planner, "shift.rescue.scenario", "write", [scenario.ids, values])
        with self.assertRaises(AccessError):
            self.rpc(self.planner, "shift.rescue.scenario", "create",
                     [[{**self.case.scenario_values(), "state": "approved"}]])

    def test_context_cannot_forge_an_internal_write(self):
        scenario = self.scenario()
        for value in (True, 1, "INTERNAL", {}):
            with self.subTest(value=value), self.assertRaises(AccessError):
                self.rpc(self.planner, "shift.rescue.scenario", "write",
                         [scenario.ids, {"state": "approved"}],
                         context={"_shift_rescue_internal": value})

    def test_evidence_is_immutable_even_for_the_system(self):
        # AccessError is a UserError in Odoo.
        review = self.approved(3)
        run, event = review.sudo().run_id, review.sudo().event_ids[0]
        for call in (lambda: run.write({"snapshot": {}}), run.unlink,
                     lambda: run.candidate_ids[0].write({"plan": {}}), run.candidate_ids.unlink,
                     lambda: event.write({"message": "x"}), event.unlink, review.sudo().unlink):
            with self.assertRaises(UserError):
                call()
        for user in (self.planner, self.supervisor):
            for model in ("shift.rescue.run", "shift.rescue.candidate", "shift.rescue.event"):
                with self.subTest(user=user.login, model=model), self.assertRaises(AccessError):
                    self.rpc(user, model, "create", [[{}]])

    def test_private_methods_are_not_remote(self):
        scenario = self.scenario()
        for model, method in (("shift.rescue.scenario", "_transition"),
                              ("shift.rescue.native", "_apply"),
                              ("shift.rescue.guard", "_claim"),
                              ("shift.rescue.run", "_process")):
            with self.subTest(method=method), self.assertRaises(AccessError):
                self.rpc(self.supervisor, model, method, [scenario.ids])

    def test_reviewed_scenario_cannot_be_edited(self):
        review = self.approved(3)
        planner = review.with_user(self.planner)
        for call in (lambda: planner.write({"reason": "x"}),
                     lambda: planner.line_ids[0].write({"locked": True}),
                     lambda: planner.line_ids[0].unlink(),
                     lambda: planner.action_simulate()):
            with self.assertRaises(UserError):
                call()

    def test_approval_needs_the_plan_on_screen(self):
        scenario = self.scenario()
        run = self.simulate(scenario)
        scenario.action_submit(self.option(run, 3).id)
        review = scenario.with_user(self.supervisor)
        for value in (False, "", self.option(run, 2).digest):
            with self.assertRaisesRegex(UserError, "not the proposed one"):
                review.action_approve(value)

    def test_candidate_of_another_scenario_is_refused(self):
        first, second = self.scenario(), self.scenario()
        foreign = self.option(self.simulate(first), 3)
        self.simulate(second)
        with self.assertRaisesRegex(UserError, "latest comparison"):
            second.action_submit(foreign.id)

    def test_two_companies(self):
        company, case = self.second_company()
        outsider = new_test_user(self.env, "t_other", "shift_rescue.group_planner",
                                 company_id=company.id, company_ids=[Command.set(company.ids)])
        scenario = self.scenario()
        with self.assertRaises(AccessError):
            scenario.with_user(outsider).get_workspace()
        self.assertFalse(self.env["shift.rescue.scenario"].with_user(outsider).search([]))
        values = case.scenario_values()
        with self.assertRaises(UserError):
            self.env["shift.rescue.scenario"].with_user(self.planner).create(values)
        other = self.env["shift.rescue.scenario"].with_user(outsider).create(values)
        self.assertEqual(other.company_id, company)
        self.assertEqual(self.option(self.simulate(other), 3).late_orders, 0)

    def test_switched_active_company(self):
        company, _case = self.second_company()
        both = new_test_user(self.env, "t_two", "shift_rescue.group_planner",
                             company_id=self.env.company.id,
                             company_ids=[Command.set([self.env.company.id, company.id])])
        scenario = self.scenario(user=both)
        away = scenario.with_context(allowed_company_ids=company.ids)
        away.invalidate_recordset()
        with self.assertRaises(AccessError):
            away.action_simulate()
        # With both active, the scenario's own company is used.
        wide = scenario.with_context(allowed_company_ids=[company.id, self.env.company.id])
        self.assertEqual(self.option(self.simulate(wide), 3).late_orders, 0)

    def test_shared_station_hides_the_other_company_but_not_its_time(self):
        company = self.env["res.company"].create({"name": "Hidden Plant"})
        shared = self.centers["b"]
        shared.resource_calendar_id.company_id = False
        shared.company_id = False
        self.env["resource.calendar.leaves"].create({
            "name": "Secret customer job", "resource_id": shared.resource_id.id,
            "calendar_id": shared.resource_calendar_id.id, "time_type": "other",
            "date_from": self.at("10:00"), "date_to": self.at("12:00")}).write(
                {"company_id": company.id})
        self.env.flush_all()
        hidden = self.env["resource.calendar.leaves"].with_user(self.planner).search(
            [("name", "=", "Secret customer job")])
        self.assertFalse(hidden)
        run = self.simulate(self.scenario())
        self.assertNotIn("Secret", str(run.snapshot))
        self.assertIn([f"wc:{shared.id:08d}", 120, 240], run.snapshot["problem"]["blocked"])

    def test_demo_builder_respects_the_company(self):
        company, case = self.second_company()
        self.assertIsInstance(case, ReferenceCase)
        self.assertEqual(case.orders["101"].company_id, company)
