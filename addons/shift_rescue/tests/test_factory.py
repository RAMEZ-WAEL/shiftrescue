"""Realistic synthetic disruptions, each on native manufacturing records."""
from datetime import timedelta
from unittest import mock

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.shift_rescue.engine import Operation, Problem, Slot
from odoo.addons.shift_rescue.engine.insight import bottleneck
from odoo.addons.shift_rescue.factory import PrintShop
from odoo.addons.shift_rescue.models import adapter as adapter_module

from .common import RescueCase


@tagged("post_install", "-at_install")
class TestFactory(RescueCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reference = cls.case
        cls.shop = PrintShop(cls.env, cls.case.day, orders=4, seed=4,
                             module="__rescue_shop__").build()
        cls.env.flush_all()

    def shop_scenario(self, **options):
        values = self.shop.scenario_values(**options)
        values.update(max_changes=8, time_limit=20)
        return self.env["shift.rescue.scenario"].with_user(self.planner).create(values)

    def best(self, run):
        return min((c for c in run.candidate_ids if c.kind == "search" and c.plan),
                   key=lambda c: (c.late_orders, c.late_minutes, c.changes))

    def approve_and_apply(self, scenario, option):
        scenario.action_submit(option.id)
        review = scenario.with_user(self.supervisor)
        self.assertEqual(review.action_approve(option.digest)["status"], "approved")
        answer = review.action_apply()
        self.assertEqual(answer["status"], "applied", answer)
        return review

    def overlaps(self, works):
        works = self.env["mrp.workorder"].union(*works)
        return works._get_conflicted_workorder_ids()

    def test_shop_is_native_and_free_of_conflicts(self):
        works = list(self.shop.work.values())
        self.assertEqual(len(works), 16)
        self.assertTrue(all(work.leave_id and work.state in ("ready", "blocked") for work in works))
        self.assertFalse(self.overlaps(works))
        speeds = {self.shop.centers[key].time_efficiency for key in ("print_1", "print_2", "bind_2")}
        self.assertEqual(speeds, {100, 50, 200})

    def test_two_simultaneous_stops(self):
        """Both stops hold in the plan and both become native time off."""
        scenario = self.shop_scenario(
            stops=(("bind_2", "08:00", "12:00"), ("fold_1", "07:00", "09:00")))
        run = self.simulate(scenario)
        self.assertEqual(len(run.snapshot["stops"]), 2)
        review = self.approve_and_apply(scenario, self.best(run))
        off = self.env["resource.calendar.leaves"].browse(review.result["outage_booking_ids"])
        self.assertEqual(off.resource_id, (self.shop.centers["bind_2"]
                                           | self.shop.centers["fold_1"]).resource_id)
        for stop in off:
            blocked = [work for work in self.shop.work.values()
                       if work.workcenter_id.resource_id == stop.resource_id
                       and work.date_start < stop.date_to and work.date_finished > stop.date_from]
            self.assertFalse(blocked)
        self.assertFalse(self.overlaps(self.shop.work.values()))

    def test_overlapping_stops_of_one_station_are_refused(self):
        with self.assertRaisesRegex(ValidationError, "overlap"):
            self.shop_scenario(
                stops=(("bind_1", "08:00", "12:00"), ("bind_1", "11:00", "13:00")))

    def test_faster_station_halves_the_booking(self):
        """Binder 2 works at 200 percent. Odoo stores the shorter duration."""
        work = next(work for key, work in self.shop.work.items()
                    if key.endswith("Bind") and work.workcenter_id == self.shop.centers["bind_2"])
        minutes = work.duration_expected
        slot = [fields.Datetime.context_timestamp(
            work.with_context(tz="Europe/Brussels"), moment).strftime("%H:%M")
            for moment in (work.date_start, work.date_finished)]
        scenario = self.shop_scenario(stops=(("bind_2", *slot),))
        run = self.simulate(scenario)
        rows = {row["key"]: dict(row["durations"]) for row in run.snapshot["problem"]["operations"]}
        durations = rows[f"wo:{work.id:08d}"]
        self.assertEqual(durations[f"wc:{self.shop.centers['bind_1'].id:08d}"], 2 * minutes)
        moved = [c for c in run.candidate_ids if c.plan and c.plan[f"wo:{work.id:08d}"][0]
                 == f"wc:{self.shop.centers['bind_1'].id:08d}"]
        if moved:
            self.approve_and_apply(scenario, moved[0])
            self.assertEqual(work.duration_expected, 2 * minutes)
            self.assertEqual(work.date_finished - work.date_start, timedelta(minutes=2 * minutes))

    def test_urgent_order(self):
        """Sales pulls order 103 forward by an hour. The plan answers for the new date."""
        relaxed = self.simulate(self.scenario())
        self.assertEqual(self.metrics(self.option(relaxed, 3)), ("optimal", 0, 0, 3))
        self.orders["103"].date_deadline = self.at("10:30")
        urgent = self.simulate(self.scenario())
        best = self.best(urgent)
        self.assertGreater(best.late_orders, 0)

    def test_conflicting_deadlines_name_the_minimum(self):
        """Two orders need the same station and hour. One of them is late in any plan."""
        self.orders["103"].date_deadline = self.at("10:30")
        run = self.simulate(self.scenario())
        self.assertEqual({(c.status, c.late_orders) for c in run.candidate_ids
                          if c.kind == "search" and c.change_limit >= 3}, {("optimal", 1)})

    def test_material_shortage_and_delay(self):
        receipt = self.case.find("receipt_102_b1")
        receipt.move_ids.date = self.at("10:00")
        run = self.simulate(self.scenario())
        rows = {row["key"]: row for row in run.snapshot["problem"]["operations"]}
        self.assertEqual(rows[f"wo:{self.work['102-B'].id:08d}"]["release"], 120)
        for option in run.candidate_ids.filtered("plan"):
            self.assertGreaterEqual(option.plan[f"wo:{self.work['102-B'].id:08d}"][1], 120)
        receipt.action_cancel()
        with self.assertRaisesRegex(UserError, "no dated supply"):
            self.scenario().action_simulate()

    def test_planned_maintenance_is_kept_free(self):
        center = self.centers["b"]
        self.env["resource.calendar.leaves"].create({
            "name": "Maintenance", "resource_id": center.resource_id.id, "time_type": "leave",
            "calendar_id": center.resource_calendar_id.id,
            "date_from": self.at("10:00"), "date_to": self.at("11:00")})
        run = self.simulate(self.scenario())
        key = f"wc:{center.id:08d}"
        for option in run.candidate_ids.filtered("plan"):
            for station, start, end in option.plan.values():
                self.assertFalse(station == key and start < 180 and end > 120)

    def test_shift_change(self):
        """The station closes for lunch and opens again. Work never spans the break."""
        calendar = self.centers["a"].resource_calendar_id
        calendar.attendance_ids.filtered(lambda row: row.dayofweek == "0").write({"hour_to": 11})
        calendar.attendance_ids = [Command.create({
            "name": "Late shift", "dayofweek": "0", "hour_from": 12, "hour_to": 14,
            "day_period": "afternoon"})]
        scenario = self.scenario()
        scenario.horizon_end = self.at("14:00")
        run = self.simulate(scenario)
        for option in run.candidate_ids.filtered("plan"):
            for _station, start, end in option.plan.values():
                self.assertFalse(start < 240 and end > 180, option.display_name)

    def test_partly_finished_work(self):
        """A running operation keeps its real times. The rest of its order follows it."""
        work = self.work["102-B"]
        work.button_start()
        work.qty_produced = 40
        self.env.flush_all()
        start, end = self.at("09:07"), self.at("10:07")
        work.write({"date_start": start, "date_finished": end})
        self.env.invalidate_all()
        scenario = self.scenario(outage=None)
        run = self.simulate(scenario)
        problem = run.snapshot["problem"]
        self.assertNotIn(f"wo:{work.id:08d}", [row["key"] for row in problem["operations"]])
        self.assertIn([f"wc:{self.centers['a'].id:08d}", 60, 135], problem["blocked"])
        rows = {row["key"]: row for row in problem["operations"]}
        self.assertEqual(rows[f"wo:{self.work['102-P'].id:08d}"]["release"], 135)
        option = self.best(run)
        self.assertGreaterEqual(option.plan[f"wo:{self.work['102-P'].id:08d}"][1], 135)
        self.approve_and_apply(scenario, option)
        self.assertEqual((work.state, work.qty_produced, work.date_start, work.date_finished),
                         ("progress", 40, start, end))

    def test_station_without_replacement(self):
        """Packing is lost for the rest of the window, so no plan exists. That is proven."""
        scenario = self.scenario(outage=None)
        scenario.write({"workcenter_id": self.centers["pack"].id, "outage_start": self.at("09:30"),
                        "outage_end": self.at("12:00")})
        run = self.simulate(scenario)
        self.assertEqual(set(run.candidate_ids.filtered(
            lambda c: c.kind == "search").mapped("status")), {"infeasible"})

    def test_what_if_extra_time_cannot_be_proposed(self):
        scenario = self.scenario()
        scenario.write({"horizon_end": self.at("13:00"), "period_ids": [Command.create({
            "kind": "extra", "workcenter_id": self.centers["a"].id,
            "date_start": self.at("12:00"), "date_end": self.at("13:00")})]})
        before = self.native_state()
        run = self.simulate(scenario)
        self.assertTrue(run.what_if)
        key = f"wc:{self.centers['a'].id:08d}"
        self.assertIn([key, 0, 300], run.snapshot["problem"]["windows"])
        with self.assertRaisesRegex(UserError, "extra working time"):
            scenario.action_submit(self.option(run, 3).id)
        self.assertEqual(self.native_state(), before)
        scenario.period_ids.unlink()
        self.assertEqual(scenario.state, "draft")
        self.assertFalse(self.simulate(scenario).what_if)

    def test_period_follows_the_scenario_rules(self):
        scenario = self.approved()
        with self.assertRaisesRegex(UserError, "no longer be edited"):
            self.env["shift.rescue.period"].with_user(self.planner).create({
                "scenario_id": scenario.id, "workcenter_id": self.centers["b"].id,
                "date_start": self.at("09:00"), "date_end": self.at("10:00")})

    def test_later_conflicts_are_reported(self):
        """Odoo lets someone overbook an applied plan. The recovery says so."""
        review = self.approved()
        review.action_apply()
        self.assertEqual(review.get_workspace()["scenario"]["conflicts"], [])
        center = self.centers["b"]
        self.env["resource.calendar.leaves"].create({
            "name": "Rush job", "resource_id": center.resource_id.id, "time_type": "other",
            "calendar_id": center.resource_calendar_id.id,
            "date_from": self.at("10:15"), "date_to": self.at("10:45")})
        self.assertEqual(review.get_workspace()["scenario"]["conflicts"],
                         ["Another booking overlaps NB/103 - Bind."])
        pack = self.work["103-P"]
        pack.write({"date_start": self.at("11:30"), "date_finished": self.at("12:00")})
        self.assertIn("NB/103 - Pack was rescheduled in Odoo.",
                      review.get_workspace()["scenario"]["conflicts"])
        self.assertEqual(review.state, "applied")

    def test_large_limits_are_compared_in_steps(self):
        limits = self.env["shift.rescue.scenario"]._limits
        self.assertEqual(limits(4), [0, 1, 2, 3, 4])
        self.assertEqual(limits(12), list(range(13)))
        self.assertEqual(limits(48), list(range(0, 49, 4)))
        self.assertEqual((len(limits(250)), limits(250)[0], limits(250)[-1]), (13, 0, 250))
        self.assertEqual(limits(24, operations=50), list(range(0, 25, 2)))
        self.assertEqual(limits(24, operations=51), [0, 6, 12, 18, 24])
        self.assertEqual(limits(3, operations=248), [0, 1, 2, 3])

    def test_without_ortools_the_old_size_limit_applies(self):
        with mock.patch.dict("os.environ", {"SHIFT_RESCUE_SOLVER_PATH": ""}):
            self.assertEqual(adapter_module.max_operations(), 32)
        self.assertEqual(adapter_module.max_operations(), 250)

    def test_guard_exists_for_every_station(self):
        center = self.env["mrp.workcenter"].create({"name": "New station"})
        guards = self.env["shift.rescue.guard"].search([("workcenter_id", "=", center.id)])
        self.assertEqual((len(guards), guards.revision), (1, 0))

    def test_insight(self):
        """Load, risk and causes are stated for the reference plan."""
        run = self.simulate(self.scenario())
        payload = run.scenario_id.get_workspace()["run"]
        plan = next(c for c in payload["candidates"] if c["kind"] == "search" and c["limit"] == 3)
        name = {center["key"]: center["name"] for center in payload["centers"]}
        self.assertEqual({name[key]: (row["available"], row["busy"], row["percent"])
                          for key, row in plan["stations"].items()}, {
            "Binding A": (150, 60, 40), "Binding B": (240, 120, 50), "Packing": (240, 90, 38)})
        self.assertEqual({row["risk"] for row in plan["orders"].values()}, {"tight"})
        two = next(c for c in payload["candidates"] if c["kind"] == "search" and c["limit"] == 2)
        self.assertEqual(two["bottleneck"]["text"], "Binding B holds up the late orders.")
        root = plan["slots"][f"wo:{self.work['103-P'].id:08d}"]["root"]
        self.assertEqual(root, "Chain: a station stop, then NB/102 - Bind, then NB/103 - Bind, "
                               "then NB/103 - Pack.")

    def test_no_single_station_is_named_when_two_share_the_highest_load(self):
        slot = [Slot(center, 0, 60) for center in ("A", "B")]
        problem = Problem(
            tuple(Operation(s.center, s.center, s, ((s.center, 60),)) for s in slot),
            {"A": 60, "B": 60}, (Slot("A", 0, 120), Slot("B", 0, 120)), (), 15)
        plan = {s.center: s for s in slot}
        self.assertIsNone(bottleneck(problem, plan, {}))
        busier = Problem(problem.operations, problem.deadlines,
                         (Slot("A", 0, 120), Slot("B", 0, 90)), (), 15)
        self.assertEqual(bottleneck(busier, plan, {}), ("B", "load"))
