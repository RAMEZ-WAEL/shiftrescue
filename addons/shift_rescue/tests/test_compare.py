"""S02 and S03: live comparisons against literal expected schedules."""
from datetime import timedelta
import json
import os
import subprocess
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.shift_rescue.models import run as run_module

from .common import RescueCase

ORIGINAL = {
    "101-B": ("Binding A", "08:00", "09:00"), "101-P": ("Packing", "09:00", "09:30"),
    "102-B": ("Binding A", "09:00", "10:00"), "102-P": ("Packing", "10:00", "10:30"),
    "103-B": ("Binding B", "09:00", "10:00"), "103-P": ("Packing", "10:30", "11:00")}
TWO = {**ORIGINAL, "102-B": ("Binding B", "10:00", "11:00"), "102-P": ("Packing", "11:00", "11:30")}
THREE = {**ORIGINAL, "102-B": ("Binding B", "09:00", "10:00"),
         "103-B": ("Binding B", "10:00", "11:00"), "103-P": ("Packing", "11:00", "11:30")}
# OR-Tools is optional. This is an installation without it.
WITHOUT_SOLVER = patch.dict(os.environ, {"SHIFT_RESCUE_SOLVER_PATH": ""})


@tagged("post_install", "-at_install")
class TestCompare(RescueCase):
    def test_reference_outcomes_from_live_records(self):
        before = self.native_state()
        scenario = self.scenario()
        run = self.simulate(scenario)
        self.assertEqual(scenario.state, "simulated")
        self.assertEqual(self.option(run, 0).status, "infeasible")
        self.assertEqual(self.option(run, 1).status, "infeasible")
        self.assertEqual(self.metrics(self.option(run, 2)), ("optimal", 1, 60, 2))
        self.assertEqual(self.local_plan(run, self.option(run, 2)), TWO)
        self.assertEqual(self.metrics(self.option(run, 3)), ("optimal", 0, 0, 3))
        self.assertEqual(self.local_plan(run, self.option(run, 3)), THREE)
        self.assertEqual(self.metrics(self.option(run, 4)), ("optimal", 0, 0, 3))
        self.assertTrue(all(c.checked for c in run.candidate_ids if c.plan))
        self.assertEqual(self.native_state(), before, "A preview must not change Odoo")

    def test_baseline_is_separate_and_honest(self):
        run = self.simulate(self.scenario())
        baseline = self.option(run, 0, "baseline")
        self.assertEqual(self.metrics(baseline), ("feasible", 1, 90, 2))
        self.assertEqual(self.local_plan(run, baseline)["102-B"], ("Binding A", "10:30", "11:30"))

    def test_no_outage_control(self):
        scenario = self.scenario(outage=None)
        run = self.simulate(scenario)
        for limit in range(5):
            self.assertEqual(self.metrics(self.option(run, limit)), ("optimal", 0, 0, 0))
            self.assertEqual(self.local_plan(run, self.option(run, limit)), ORIGINAL)
        with self.assertRaisesRegex(UserError, "changes nothing"):
            scenario.action_submit(self.option(run, 4).id)

    def test_locking_103_removes_the_on_time_option(self):
        run = self.simulate(self.scenario(locked=("101", "103")))
        for limit in (2, 3, 4):
            self.assertEqual(self.metrics(self.option(run, limit)), ("optimal", 1, 60, 2))

    def test_shorter_outage_changes_the_answer(self):
        # Free again at 09:30, so 102 stays on A. Packing is taken by 103 from 10:30
        # to 11:00, so 102 still packs at 11:00.
        run = self.simulate(self.scenario(outage=("09:00", "09:30")))
        self.assertEqual(self.metrics(self.option(run, 2)), ("optimal", 1, 60, 2))
        self.assertEqual(self.local_plan(run, self.option(run, 2)), {
            **ORIGINAL, "102-B": ("Binding A", "09:30", "10:30"),
            "102-P": ("Packing", "11:00", "11:30")})
        self.assertEqual(self.metrics(self.option(run, 3)), ("optimal", 0, 0, 3))

    def test_later_deadline_makes_two_changes_enough(self):
        self.orders["102"].date_deadline = self.at("11:30")
        run = self.simulate(self.scenario())
        self.assertEqual(self.metrics(self.option(run, 2)), ("optimal", 0, 0, 2))

    def test_tighter_deadline_makes_the_third_change_useless(self):
        self.orders["103"].date_deadline = self.at("11:00")
        run = self.simulate(self.scenario())
        self.assertEqual(self.option(run, 3).late_orders, 1)
        self.assertEqual(self.option(run, 3).late_minutes, 30)

    def test_workspace_explains_the_plan(self):
        scenario = self.scenario()
        self.simulate(scenario)
        data = scenario.get_workspace()
        two, three = data["run"]["candidates"][2:4]
        self.assertIn("One more change", two["next"]["text"])
        self.assertEqual(two["next"]["limit"], 3)
        self.assertFalse(three["next"])
        slot = three["slots"][f"wo:{self.work['103-B'].id:08d}"]
        self.assertTrue(slot["changed"])
        self.assertIn("NB/102 - Bind takes over its original slot", slot["reason"])
        self.assertEqual(sum(s["changed"] for s in three["slots"].values()), 3)

    def test_trade_off_says_what_it_gains_and_costs(self):
        word = self.env["shift.rescue.scenario"]._word_tradeoff
        for extra, base, better, text in (
                (2, (2, 1980), (2, 1635),
                 "2 more changes save 345 late minutes. Late orders stay at 2."),
                (1, (1, 60), (1, 15), "One more change saves 45 late minutes. Late orders stay at 1."),
                (1, (1, 16), (1, 15), "One more change saves 1 late minute. Late orders stay at 1."),
                (2, (2, 900), (1, 825),
                 "2 more changes bring late orders from 2 to 1 and save 75 late minutes."),
                (1, (1, 60), (0, 0),
                 "One more change brings late orders from 1 to 0 and saves 60 late minutes."),
                # Recorded in docs/evidence/benchmark-13-limits.json. The old text said "save -795".
                (21, (4, 3210), (3, 4005), "21 more changes bring late orders from 4 to 3, "
                 "but add 795 late minutes in total."),
                (1, (2, 90), (1, 91), "One more change brings late orders from 2 to 1, "
                 "but adds 1 late minute in total."),
                (3, (2, 90), (1, 90), "3 more changes bring late orders from 2 to 1. "
                 "Total late minutes stay the same."),
                (1, (2, 90), (1, 90), "One more change brings late orders from 2 to 1. "
                 "Total late minutes stay the same.")):
            with self.subTest(extra=extra, base=base, better=better):
                self.assertEqual(word(extra, base, better), text)

    def test_trade_off_in_arabic(self):
        self.env["res.lang"]._activate_lang("ar_001")
        word = self.env["shift.rescue.scenario"].with_context(lang="ar_001")._word_tradeoff
        english = self.env["shift.rescue.scenario"]._word_tradeoff
        for extra in (1, 3):
            for base, better in (((2, 90), (2, 85)), ((2, 90), (1, 85)), ((2, 90), (1, 95)),
                                 ((2, 90), (1, 90)), ((2, 90), (2, 89))):
                with self.subTest(extra=extra, base=base, better=better):
                    text = word(extra, base, better)
                    self.assertNotEqual(text, english(extra, base, better))
                    self.assertNotRegex(text, r"[A-Za-z]|%|-\d")
        self.assertIn("يزيد بمقدار 5 د", word(3, (2, 90), (1, 95)))
        self.assertIn("يقل التأخير بمقدار 5 د", word(3, (2, 90), (2, 85)))

    def test_trade_off_is_silent_without_an_improvement(self):
        def option(limit, orders, minutes, slots=True):
            return {"limit": limit, "late_orders": orders, "late_minutes": minutes, "slots": slots}
        following = self.env["shift.rescue.scenario"]._next_tradeoff
        chosen = option(2, 1, 60)
        self.assertFalse(following(chosen, []))
        self.assertFalse(following(chosen, [option(3, 1, 60), option(4, 1, 60)]))
        self.assertFalse(following(chosen, [option(3, 0, 0, slots=False)]))
        # The first limit that helps is named, not the one next to the choice.
        self.assertEqual(following(chosen, [option(3, 1, 60), option(4, 1, 30)]), {
            "limit": 4, "text": "2 more changes save 30 late minutes. Late orders stay at 1."})
        stuck = option(0, 0, 0, slots=False)
        self.assertEqual(following(stuck, [option(1, 1, 60)])["text"],
                         "Allow one more change to get a working plan.")
        self.assertEqual(following(stuck, [option(2, 1, 60)])["text"],
                         "Allow 2 more changes to get a working plan.")

    def test_editing_inputs_detaches_the_comparison(self):
        scenario = self.scenario()
        first = self.simulate(scenario)
        scenario.line_ids.filtered(lambda line: line.workorder_id == self.work["103-B"]).locked = True
        self.assertEqual(scenario.state, "draft")
        self.assertFalse(scenario.run_id)
        second = self.simulate(scenario)
        self.assertNotEqual(first.fingerprint, second.fingerprint)
        self.assertEqual(scenario.run_ids, second | first)

    def test_editing_only_the_reason_keeps_the_comparison(self):
        scenario = self.scenario()
        run = self.simulate(scenario)
        scenario.reason = "Motor repair takes longer"
        self.assertEqual((scenario.state, scenario.run_id), ("simulated", run))

    def fine_grid_scenario(self):
        for work in self.work.values():
            work.workcenter_id.resource_calendar_id.attendance_ids.write({"hour_to": 18})
        scenario = self.scenario()
        scenario.write({"step_minutes": "5", "horizon_end": self.at("08:00") + timedelta(days=14)})
        return scenario

    def test_too_many_start_times_are_refused_before_the_search(self):
        scenario = self.fine_grid_scenario()
        with WITHOUT_SOLVER, self.assertRaisesRegex(UserError, "increase the grid interval"):
            scenario.action_simulate()
        self.assertFalse(scenario.run_ids)

    def test_many_start_times_are_solved_with_the_constraint_solver(self):
        option = self.option(self.simulate(self.fine_grid_scenario()), 3)
        self.assertEqual((option.status, option.engine, option.late_orders, option.changes),
                         ("optimal", "cpsat", 0, 3))

    def test_late_old_run_does_not_replace_a_newer_one(self):
        scenario = self.scenario()
        scenario.action_simulate()
        old = scenario.sudo().run_id
        run_module.internal(scenario).write({"state": "draft"})
        scenario.action_simulate({"max_changes": 2})
        new = scenario.sudo().run_id
        old._process()
        self.assertEqual((scenario.state, scenario.run_id), ("queued", new))
        new._process()
        self.assertEqual((scenario.state, scenario.run_id), ("simulated", new))

    def test_search_limit_is_reported(self):
        scenario = self.scenario()
        scenario.write({"node_limit": 1})
        with WITHOUT_SOLVER:
            run = self.simulate(scenario)
        self.assertEqual(self.option(run, 0).status, "infeasible")
        # Two changes: the delay policy seeds a plan, which stays unproven.
        self.assertEqual(self.option(run, 2).status, "feasible")

    def test_the_constraint_solver_continues_where_the_node_limit_ends(self):
        scenario = self.scenario()
        scenario.write({"node_limit": 1})
        option = self.option(self.simulate(scenario), 2)
        self.assertEqual((option.status, option.engine, option.late_orders, option.late_minutes),
                         ("optimal", "cpsat", 1, 60))

    def test_worker_failure_ends_in_a_visible_state(self):
        scenario = self.scenario()
        with patch.object(run_module, "solve_in_worker", side_effect=OSError("no process")), \
                self.assertLogs("odoo.addons.shift_rescue.models.run", "ERROR"):
            run = self.simulate(scenario)
        self.assertEqual((run.status, scenario.state), ("failed", "draft"))
        self.assertNotIn("no process", run.error)

    def test_plans_found_before_an_interruption_are_kept(self):
        """The process reports better plans early. A line cut in half is ignored."""
        scenario = self.scenario()
        reference = self.option(self.simulate(self.scenario()), 3)
        early = json.dumps({
            "limit": 3, "status": "feasible", "engine": "cpsat", "bounds": None, "nodes": 0,
            "elapsed_ms": 1, "reproducible": False, "plan": reference.plan,
            "metrics": [reference.late_orders, reference.late_minutes, reference.changes,
                        reference.drift]})
        stopped = subprocess.TimeoutExpired("worker", 1, output=f"{early}\n{early[:40]}".encode())
        with patch.object(run_module.subprocess, "run", side_effect=stopped):
            run = self.simulate(scenario)
        option = self.option(run, 3)
        self.assertEqual((option.status, option.plan, option.reproducible),
                         ("feasible", reference.plan, False))
        self.assertEqual(self.option(run, 2).status, "unknown")
        self.assertTrue(run.error)

    def test_interrupted_worker_reports_unknown(self):
        scenario = self.scenario()
        with patch.object(run_module, "solve_in_worker", return_value=([], "stopped")):
            run = self.simulate(scenario)
        self.assertEqual(self.option(run, 3).status, "unknown")
        self.assertTrue(run.error)
        with self.assertRaisesRegex(UserError, "no valid plan"):
            scenario.action_submit(self.option(run, 3).id)

    def test_forged_worker_answer_is_rejected(self):
        original = run_module.solve_in_worker

        def tampered(*args):
            rows, note = original(*args)
            rows[3]["metrics"] = [0, 0, 0, 0]
            return rows, note
        scenario = self.scenario()
        with patch.object(run_module, "solve_in_worker", tampered), \
                self.assertLogs("odoo.addons.shift_rescue.models.run", "ERROR"):
            self.simulate(scenario)
        self.assertEqual(scenario.state, "draft")
