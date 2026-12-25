"""S07 with real, committed, independent PostgreSQL transactions.

Odoo's test classes share one connection, so they cannot show a race. This
script runs on a disposable copy of the test database only.
"""
from contextlib import contextmanager
from datetime import date, timedelta
import sys
import threading
import time
import unittest
from unittest.mock import patch

from odoo_env import environment, setup

ARGS = setup()
if not ARGS.database.startswith("shiftrescue_transactions"):
    sys.exit("Refusing to run outside a disposable database")

import odoo  # noqa: E402
from odoo import Command, fields  # noqa: E402
from odoo.addons.shift_rescue.models.guard import STATIONS, ShiftRescueGuard  # noqa: E402
from odoo.addons.shift_rescue.models.native import ShiftRescueNative  # noqa: E402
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
        # Odoo waits up to 32 random seconds between tries. The order of events does not
        # depend on that pause, so these tests keep it short.
        pause = patch("odoo.service.model.random.uniform", lambda low, high: 0.05)
        pause.start()
        cls.addClassCleanup(pause.stop)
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
        with patch.object(ShiftRescueGuard, "_claim", lambda guard, center_ids: None), \
                patch.object(ShiftRescueNative, "_current_view",
                             lambda native, scenario: scenario._capture_or_reason()):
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

    # -- native bookings against an apply --------------------------------------------
    def booking(self, session, center="b", start="10:00", end="11:00"):
        """An ordinary Odoo reservation of station time, through the ORM."""
        case = ReferenceCase(session.env, self.day, self.batch, module="__transactions__")
        station = case.find(f"center_{center}")
        booking = session.env["resource.calendar.leaves"].sudo().create({
            "name": "Outside booking", "resource_id": station.resource_id.id,
            "calendar_id": station.resource_calendar_id.id, "time_type": "other",
            "date_from": case.at(start), "date_to": case.at(end)})
        session.env.flush_all()
        return booking.id

    def outside_overlaps(self):
        """Bookings of other work that overlap a scheduled work order, in plain SQL."""
        with environment(ARGS.database) as env:
            env.cr.execute("""
                SELECT count(*) FROM mrp_workorder w
                  JOIN resource_calendar_leaves mine ON mine.id = w.leave_id
                  JOIN resource_calendar_leaves other
                    ON other.resource_id = mine.resource_id AND other.id != mine.id
                   AND other.date_from < mine.date_to AND mine.date_from < other.date_to
                 WHERE w.id = ANY(%s)""", [list(self.work.values())])
            return env.cr.fetchone()[0]

    def in_thread(self, call):
        """Start ``call`` in a thread. Return a function that waits for its answer."""
        box = {}

        def run():
            try:
                box["answer"] = call()
            except Exception as error:  # noqa: BLE001 - handed to the test.
                box["error"] = error
        thread = threading.Thread(target=run, daemon=True)
        thread.start()

        def wait(seconds=40):
            thread.join(seconds)
            self.assertFalse(thread.is_alive(), "The transaction never finished")
            if "error" in box:
                raise box["error"]
            return box["answer"]
        wait.thread = thread
        return wait

    def test_booking_committed_while_apply_waits(self):
        """The booking is open when apply starts and commits before apply can validate."""
        scenario_id, _digest = self.proposal()
        before = self.schedule()
        with Session(self.users["x_operator"]) as native, Session(self.users["x_first"]) as one:
            self.booking(native)
            answer = self.in_thread(
                lambda: one.request(one.scenario(scenario_id).action_apply))
            answer.thread.join(1)
            native.cr.commit()
            self.assertEqual(answer()["status"], "stale")
        self.assertEqual(self.schedule(), before)
        self.assertEqual(self.outside_overlaps(), 0)

    def test_booking_between_validation_and_commit(self):
        """The reported race. Apply has validated and written, but not committed."""
        scenario_id, _digest = self.proposal()
        with Session(self.users["x_operator"]) as native, Session(self.users["x_first"]) as one:
            self.assertEqual(one.scenario(scenario_id).action_apply()["status"], "applied")
            one.env.flush_all()
            seen = []

            def book():
                """Like Odoo's planner: look at the station, then take a free slot."""
                case = ReferenceCase(native.env, self.day, self.batch, module="__transactions__")
                station = case.find("center_b")
                taken = native.env["resource.calendar.leaves"].sudo().search_count([
                    ("resource_id", "=", station.resource_id.id),
                    ("date_from", "<", case.at("11:00")), ("date_to", ">", case.at("10:00"))])
                seen.append(taken)
                if not taken:
                    self.booking(native)
                return taken
            answer = self.in_thread(lambda: native.request(book))
            answer.thread.join(1)
            self.assertTrue(answer.thread.is_alive(), "The booking did not wait for the apply")
            one.cr.commit()
            self.assertEqual(answer(), 1)
            native.cr.commit()
        self.assertEqual(seen, [0, 1], "The booking was not restarted on fresh data")
        self.assertEqual(self.outside_overlaps(), 0)

    @contextmanager
    def without_triggers(self):
        """The database as it is without this addon's booking triggers."""
        def switch(word):
            with environment(ARGS.database) as env:
                for table in STATIONS:
                    env.cr.execute(f"ALTER TABLE {table} {word} TRIGGER USER")
        switch("DISABLE")
        try:
            yield
        finally:
            switch("ENABLE")

    def test_without_the_triggers_a_late_booking_slips_through(self):
        """Counterexample: the addon's own locks cannot see an ordinary booking."""
        scenario_id, _digest = self.proposal()
        with self.without_triggers(), Session(self.users["x_first"]) as one, \
                Session(self.users["x_operator"]) as native:
            self.assertEqual(one.scenario(scenario_id).action_apply()["status"], "applied")
            native.request(lambda: self.booking(native))
            native.cr.commit()
            one.cr.commit()
        self.assertEqual(self.outside_overlaps(), 1)

    def test_plain_sql_booking_is_coordinated_too(self):
        scenario_id, _digest = self.proposal()
        with Session(self.users["x_operator"]) as native, Session(self.users["x_first"]) as one:
            case = ReferenceCase(native.env, self.day, self.batch, module="__transactions__")
            station = case.find("center_b")
            native.cr.execute("""
                INSERT INTO resource_calendar_leaves
                    (name, resource_id, calendar_id, date_from, date_to, time_type)
                VALUES ('Imported', %s, %s, %s, %s, 'other')""", [
                station.resource_id.id, station.resource_calendar_id.id,
                case.at("10:00"), case.at("11:00")])
            answer = self.in_thread(lambda: one.request(one.scenario(scenario_id).action_apply))
            answer.thread.join(1)
            native.cr.commit()
            self.assertEqual(answer()["status"], "stale")
        self.assertEqual(self.outside_overlaps(), 0)

    def test_long_booking_makes_apply_ask_for_a_retry(self):
        """An apply never hangs behind a transaction that stays open."""
        scenario_id, _digest = self.proposal()
        before = self.schedule()
        with Session(self.users["x_operator"]) as native, Session(self.users["x_first"]) as one:
            self.booking(native)
            with self.assertRaisesRegex(UserError, "Try again in a moment"):
                one.request(one.scenario(scenario_id).action_apply)
            one.cr.rollback()
            native.cr.rollback()
        self.assertEqual(self.schedule(), before)
        self.assertEqual(self.state(scenario_id)[0], "approved")
        with Session(self.users["x_first"]) as one:
            self.assertEqual(one.request(one.scenario(scenario_id).action_apply)["status"], "applied")

    def test_ordinary_bookings_do_not_wait_for_each_other(self):
        self.proposal()
        with Session(self.users["x_operator"]) as one, Session(self.users["x_operator"]) as two:
            self.booking(one, start="11:00", end="11:30")
            started = time.monotonic()
            self.booking(two, start="11:30", end="12:00")
            self.assertLess(time.monotonic() - started, 1)
            two.cr.commit()
            one.cr.commit()

    def test_rolled_back_apply_releases_the_booking(self):
        """The waiting booking continues at once and needs no restart."""
        scenario_id, _digest = self.proposal()
        before, tries = self.schedule(), []
        with Session(self.users["x_operator"]) as native, Session(self.users["x_first"]) as one:
            self.assertEqual(one.scenario(scenario_id).action_apply()["status"], "applied")
            one.env.flush_all()

            def book():
                tries.append(1)
                return self.booking(native)
            answer = self.in_thread(lambda: native.request(book))
            answer.thread.join(1)
            one.cr.rollback()
            answer()
            native.cr.commit()
        self.assertEqual(len(tries), 1)
        self.assertEqual(self.schedule(), before)
        self.assertEqual(self.state(scenario_id)[0], "approved")

    def changed_during_apply(self, change):
        """Commit ``change`` after apply took its view and before it holds the guard."""
        scenario_id, _digest = self.proposal()
        before = self.schedule()
        with Session(self.users["x_first"]) as one:
            with environment(ARGS.database) as env:
                change(ReferenceCase(env, self.day, self.batch, module="__transactions__"))
            answer = one.request(one.scenario(scenario_id).action_apply)
        self.assertEqual(self.schedule(), before)
        return answer

    def test_concurrent_resource_changes(self):
        def time_off(case):
            station = case.find("center_pack")
            case.env["resource.calendar.leaves"].create({
                "name": "Inspection", "resource_id": station.resource_id.id, "time_type": "leave",
                "calendar_id": station.resource_calendar_id.id,
                "date_from": case.at("11:00"), "date_to": case.at("11:30")})

        def shorter_shift(case):
            """A calendar of its own, so later tests keep their shift."""
            station = case.find("center_pack")
            calendar = station.resource_calendar_id.copy()
            calendar.attendance_ids.write({"hour_to": 11})
            station.resource_calendar_id = calendar

        def slower_station(case):
            case.find("center_b").time_efficiency = 50

        def restore(station_name, field, value):
            with environment(ARGS.database) as env:
                case = ReferenceCase(env, self.day, self.batch, module="__transactions__")
                case.find(station_name)[field] = value
        with environment(ARGS.database) as env:
            calendar = ReferenceCase(env, self.day, self.batch, module="__transactions__").build(
                ).centers["pack"].resource_calendar_id.id
        for change, undo in (
                (shorter_shift, ("center_pack", "resource_calendar_id", calendar)),
                (slower_station, ("center_b", "time_efficiency", 100)), (time_off, None)):
            with self.subTest(change.__name__):
                try:
                    self.assertEqual(self.changed_during_apply(change)["status"], "stale")
                finally:
                    if undo:
                        restore(*undo)

    def test_calendar_change_waits_for_an_open_apply(self):
        scenario_id, _digest = self.proposal()
        with Session(odoo.SUPERUSER_ID) as admin, Session(self.users["x_first"]) as one:
            self.assertEqual(one.scenario(scenario_id).action_apply()["status"], "applied")
            one.env.flush_all()
            case = ReferenceCase(admin.env, self.day, self.batch, module="__transactions__")
            calendar = case.find("center_pack").resource_calendar_id

            def change():
                calendar.tz = "Europe/Paris"
                admin.env.flush_all()
            answer = self.in_thread(lambda: admin.request(change))
            answer.thread.join(1)
            self.assertTrue(answer.thread.is_alive())
            one.cr.commit()
            answer()
            admin.cr.rollback()

    def test_interrupted_worker_is_recovered(self):
        """The server dies mid-search. The next scheduled run closes it visibly."""
        with environment(ARGS.database) as env:
            case = ReferenceCase(env, self.day, self.batch, module="__transactions__").build()
            scenario = env["shift.rescue.scenario"].with_user(self.users["x_planner"]).create(
                case.scenario_values())
            scenario.action_simulate()
            run = scenario.sudo().run_id
            internal(run).write({"status": "running", "started_at": fields.Datetime.subtract(
                fields.Datetime.now(), seconds=run.time_limit + 120)})
            scenario_id, run_id = scenario.id, run.id
        with Session(self.users["x_planner"]) as lost:  # The search itself was never committed.
            internal(lost.env["shift.rescue.run"].browse(run_id))._fail("never committed")
            lost.cr.rollback()
        with environment(ARGS.database) as env:
            env["shift.rescue.run"]._cron_process()
        self.assertEqual(self.state(scenario_id)[0], "draft")
        with environment(ARGS.database) as env:
            run = env["shift.rescue.run"].browse(run_id)
            self.assertEqual((run.status, "interrupted" in run.error), ("failed", True))
        with Session(self.users["x_planner"]) as again:
            again.request(again.scenario(scenario_id).action_simulate)
        self.assertEqual(self.state(scenario_id)[0], "queued")

    def test_time_off_for_everyone_is_coordinated(self):
        """A holiday names no station. It still concerns all of them."""
        scenario_id, _digest = self.proposal()
        with Session(odoo.SUPERUSER_ID) as admin, Session(self.users["x_first"]) as one:
            case = ReferenceCase(admin.env, self.day, self.batch, module="__transactions__")
            holiday = admin.env["resource.calendar.leaves"].create({
                "name": "Holiday", "date_from": case.at("08:00"), "date_to": case.at("12:00"),
                "calendar_id": case.find("center_a").resource_calendar_id.id})
            admin.env.flush_all()
            answer = self.in_thread(lambda: one.request(one.scenario(scenario_id).action_apply))
            answer.thread.join(1)
            admin.cr.commit()
            self.assertEqual(answer()["status"], "stale")
            admin.env["resource.calendar.leaves"].browse(holiday.id).unlink()
            admin.env.flush_all()
            admin.cr.commit()

    def test_cost_of_the_triggers_on_ordinary_bookings(self):
        """Time for 2,000 bookings with and without the triggers. Reported, loosely bounded."""
        with environment(ARGS.database) as env:
            case = ReferenceCase(env, self.day, self.batch, module="__transactions__")
            station = case.find("center_b")
            row = [station.resource_id.id, station.resource_calendar_id.id]
        insert = """INSERT INTO resource_calendar_leaves
                        (name, resource_id, calendar_id, date_from, date_to, time_type)
                    VALUES ('Cost', %s, %s, '2020-01-01 08:00', '2020-01-01 09:00', 'other')"""

        def measure():
            best = 1e9
            for _again in range(3):
                with Session(odoo.SUPERUSER_ID) as session:
                    started = time.perf_counter()
                    for _number in range(2000):
                        session.cr.execute(insert, row)
                    best = min(best, time.perf_counter() - started)
                    session.cr.rollback()
            return best / 2
        with self.without_triggers():
            plain = measure()
        guarded = measure()
        print(f"TRIGGER COST {plain:.3f} ms without, {guarded:.3f} ms with, per booking", flush=True)
        self.assertLess(guarded - plain, 1)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
