"""S07 with real, committed, independent PostgreSQL transactions.

Odoo's test classes share one connection, so they cannot show a race. This
script runs on a disposable copy of the test database only.
"""
from datetime import date, timedelta
import sys
import threading
import unittest
from unittest.mock import patch

from odoo_env import environment, setup

ARGS = setup()
if not ARGS.database.startswith("shiftrescue_transactions"):
    sys.exit("Refusing to run outside a disposable database")

import odoo  # noqa: E402
from odoo import Command, fields  # noqa: E402
from odoo.addons.shift_rescue.models.native import ShiftRescueGuard  # noqa: E402
from odoo.addons.shift_rescue.models.run import internal  # noqa: E402
from odoo.addons.shift_rescue.reference import ReferenceCase  # noqa: E402
from odoo.exceptions import UserError  # noqa: E402
from odoo.modules.registry import Registry  # noqa: E402
from odoo.service.model import retrying  # noqa: E402

FIRST_DAY = date.today() + timedelta(days=14 - date.today().weekday())


class Session:
    """One user with an own connection. Its snapshot starts with the first query."""

    def __init__(self, user):
        self.cr = Registry(ARGS.database).cursor()
        self.env = odoo.api.Environment(self.cr, user, {})
        self.cr.execute("SELECT count(*) FROM shift_rescue_scenario")

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.cr.close()

    def scenario(self, scenario_id):
        return self.env["shift.rescue.scenario"].browse(scenario_id)

    def request(self, call):
        """Run and commit the way an Odoo web request does, including retries."""
        return retrying(call, self.env)


class TransactionTest(unittest.TestCase):
    batch = 0

    @classmethod
    def setUpClass(cls):
        with environment(ARGS.database) as env:
            cls.users = {}
            for login, group in (("x_planner", "planner"), ("x_first", "supervisor"),
                                 ("x_second", "supervisor"), ("x_operator", None)):
                cls.users[login] = env["res.users"].create({
                    "name": login, "login": login, "group_ids": [Command.set([
                        env.ref("base.group_user").id,
                        env.ref(f"shift_rescue.group_{group}" if group
                                else "mrp.group_mrp_user").id])]}).id

    def setUp(self):
        TransactionTest.batch += 1
        number = TransactionTest.batch
        self.day = FIRST_DAY + timedelta(days=7 * (number // 5) + number % 5)
        with environment(ARGS.database) as env:
            case = ReferenceCase(env, self.day, number, module="__transactions__").build()
            self.work = {key: work.id for key, work in case.work.items()}

    def proposal(self, orders=("101", "102", "103"), center="a", outage=("09:00", "10:30"),
                 limit=3, approve=True):
        with environment(ARGS.database) as env:
            case = ReferenceCase(env, self.day, self.batch, module="__transactions__").build()
            values = case.scenario_values(outage=outage)
            values["workcenter_id"] = case.centers[center].id
            values["line_ids"] = [Command.create({"workorder_id": work.id, "locked": key[:3] == "101"})
                                  for key, work in case.work.items() if key[:3] in orders]
            scenario = env["shift.rescue.scenario"].with_user(self.users["x_planner"]).create(values)
            scenario.action_simulate()
            run = scenario.sudo().run_id
            internal(run).write({"status": "running", "started_at": fields.Datetime.now()})
            run._process()
            candidate = run.candidate_ids.filtered(
                lambda row: row.kind == "search" and row.change_limit == limit)
            scenario.action_submit(candidate.id)
            if approve:
                scenario.with_user(self.users["x_first"]).action_approve(candidate.digest)
            return scenario.id, candidate.digest

    def schedule(self):
        with environment(ARGS.database) as env:
            rows = env["mrp.workorder"].browse(self.work.values())
            return {key: (row.workcenter_id.name, row.date_start, row.date_finished, row.leave_id.id)
                    for key, row in zip(self.work, rows, strict=True)}

    def state(self, scenario_id):
        with environment(ARGS.database) as env:
            row = env["shift.rescue.scenario"].browse(scenario_id)
            return row.state, row.event_ids.mapped("new_state")

    def overlaps(self):
        """Independent double-booking check in plain SQL."""
        with environment(ARGS.database) as env:
            env.cr.execute("""
                SELECT count(*) FROM mrp_workorder a JOIN mrp_workorder b
                    ON a.id < b.id AND a.workcenter_id = b.workcenter_id
                   AND a.date_start < b.date_finished AND b.date_start < a.date_finished
                 WHERE a.id = ANY(%s) AND b.id = ANY(%s)""", [list(self.work.values())] * 2)
            return env.cr.fetchone()[0]

    # -- tests -------------------------------------------------------------------
    def test_second_apply_meets_the_lock(self):
        scenario_id, _digest = self.proposal()
        with Session(self.users["x_first"]) as one, Session(self.users["x_second"]) as two:
            self.assertEqual(one.scenario(scenario_id).action_apply()["status"], "applied")
            with self.assertRaisesRegex(UserError, "being processed"):
                two.request(two.scenario(scenario_id).action_apply)
            one.cr.commit()
        applied = self.schedule()
        with Session(self.users["x_second"]) as two:
            answer = two.request(two.scenario(scenario_id).action_apply)
        self.assertTrue(answer["repeated"])
        self.assertEqual(self.schedule(), applied)
        self.assertEqual(self.state(scenario_id)[1].count("applied"), 1)

    def test_apply_from_an_old_snapshot_restarts(self):
        scenario_id, _digest = self.proposal()
        with Session(self.users["x_second"]) as old:  # Snapshot taken before the first apply.
            with Session(self.users["x_first"]) as one:
                one.request(one.scenario(scenario_id).action_apply)
            applied = self.schedule()
            answer = old.request(old.scenario(scenario_id).action_apply)
        self.assertEqual((answer["status"], answer["repeated"]), ("applied", True))
        self.assertEqual(self.schedule(), applied)

    def test_two_scenarios_on_the_same_work(self):
        first, _digest = self.proposal(limit=3)
        second, _digest = self.proposal(limit=2)
        with Session(self.users["x_second"]) as old:
            with Session(self.users["x_first"]) as one:
                one.request(one.scenario(first).action_apply)
            applied = self.schedule()
            answer = old.request(old.scenario(second).action_apply)
        self.assertEqual(answer["status"], "stale")
        self.assertEqual(self.schedule(), applied)
        self.assertEqual(self.overlaps(), 0)

    def competing_stations(self):
        """Different orders, both plans want Binding B from 10:00 to 11:00."""
        first, _digest = self.proposal(orders=("102",), limit=2)
        second, _digest = self.proposal(orders=("103",), center="b", outage=("09:00", "10:00"),
                                        limit=2)
        with Session(self.users["x_second"]) as old:
            with Session(self.users["x_first"]) as one:
                self.assertEqual(
                    one.request(one.scenario(first).action_apply)["status"], "applied")
            return old.request(old.scenario(second).action_apply)

    def test_shared_station_with_disjoint_orders(self):
        self.assertEqual(self.competing_stations()["status"], "stale")
        self.assertEqual(self.overlaps(), 0)

    def test_without_the_guard_the_same_race_double_books(self):
        """Counterexample: row locks alone let the second plan through."""
        with patch.object(ShiftRescueGuard, "_claim", lambda guard, center_ids: None):
            self.assertEqual(self.competing_stations()["status"], "applied")
        self.assertGreater(self.overlaps(), 0)

    def test_two_supervisors_approve(self):
        scenario_id, digest = self.proposal(approve=False)
        with Session(self.users["x_second"]) as old:
            with Session(self.users["x_first"]) as one:
                one.request(lambda: one.scenario(scenario_id).action_approve(digest))
            with self.assertRaisesRegex(UserError, "not available"):
                old.request(lambda: old.scenario(scenario_id).action_approve(digest))
        self.assertEqual(self.state(scenario_id)[1].count("approved"), 1)

    def test_native_edit_in_progress(self):
        scenario_id, _digest = self.proposal()
        with Session(self.users["x_operator"]) as shopfloor:
            work = shopfloor.env["mrp.workorder"].browse(self.work["103-P"])
            work.write({"date_start": work.date_start + timedelta(minutes=30),
                        "date_finished": work.date_finished + timedelta(minutes=30)})
            shopfloor.env.flush_all()
            before = self.schedule()
            with Session(self.users["x_first"]) as one:
                with self.assertRaisesRegex(UserError, "changing these work orders"):
                    one.request(one.scenario(scenario_id).action_apply)
            self.assertEqual(self.schedule(), before)
            shopfloor.cr.commit()
        with Session(self.users["x_first"]) as one:
            answer = one.request(one.scenario(scenario_id).action_apply)
        self.assertEqual(answer["status"], "stale")

    def test_simultaneous_applies_finish_without_deadlock(self):
        first, _digest = self.proposal(limit=3)
        second, _digest = self.proposal(limit=2)
        gate, answers = threading.Barrier(2, timeout=30), {}

        def run(user, scenario_id):
            with Session(self.users[user]) as session:
                gate.wait()
                try:
                    answers[user] = session.request(
                        session.scenario(scenario_id).action_apply)["status"]
                except UserError as error:
                    answers[user] = str(error)
        threads = [threading.Thread(target=run, args=row)
                   for row in (("x_first", first), ("x_second", second))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
            self.assertFalse(thread.is_alive())
        self.assertEqual(list(answers.values()).count("applied"), 1, answers)
        self.assertEqual(self.overlaps(), 0)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
