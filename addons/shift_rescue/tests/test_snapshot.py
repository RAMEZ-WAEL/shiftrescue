"""S02 and S04: what is read from Odoo, and what is refused."""
from datetime import datetime, timedelta

from pytz import UTC, timezone

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.shift_rescue.models.adapter import Clock
from odoo.addons.shift_rescue.reference import ReferenceCase

from .common import RescueCase, future_weekday


@tagged("post_install", "-at_install")
class TestSnapshot(RescueCase):
    def capture(self, scenario):
        return self.env["shift.rescue.adapter"].with_user(self.planner)._capture(scenario)

    def rows(self, snapshot):
        ids = {f"wo:{work.id:08d}": label for label, work in self.work.items()}
        return {ids[row["key"]]: row for row in snapshot["problem"]["operations"]}

    def refuse(self, text, scenario=None):
        with self.assertRaisesRegex(UserError, text):
            self.capture(scenario or self.scenario())

    def test_reference_case_is_native(self):
        self.assertEqual(len(self.orders), 3)
        self.assertEqual(len(self.work), 6)
        for work in self.work.values():
            self.assertEqual(work.leave_id.resource_id, work.workcenter_id.resource_id)
            self.assertEqual(work.leave_id.date_from, work.date_start)
        self.assertEqual(self.work["102-P"].blocked_by_workorder_ids, self.work["102-B"])
        self.assertEqual(self.orders["101"].reservation_state, "assigned")
        self.assertEqual(self.orders["102"].reservation_state, "confirmed")
        self.assertTrue(all(order.is_planned for order in self.orders.values()))

    def test_building_twice_adds_nothing(self):
        before = self.native_state()
        again = ReferenceCase(self.env, self.case.day, module="__rescue_test__").build()
        self.assertEqual(again.created, 0)
        self.assertEqual(again.work, self.work)
        self.assertEqual(self.native_state(), before)

    def test_source_fields(self):
        a, b, pack = (f"wc:{self.centers[k].id:08d}" for k in ("a", "b", "pack"))
        snapshot = self.capture(self.scenario())
        self.assertEqual(snapshot["tz"], "Europe/Brussels")
        rows = self.rows(snapshot)
        self.assertEqual({key: row["original"] for key, row in rows.items()}, {
            "101-B": [a, 0, 60], "101-P": [pack, 60, 90],
            "102-B": [a, 60, 120], "102-P": [pack, 120, 150],
            "103-B": [b, 60, 120], "103-P": [pack, 150, 180]})
        self.assertEqual({key: row["release"] for key, row in rows.items()}, {
            "101-B": 0, "101-P": 0, "102-B": 60, "102-P": 0, "103-B": 60, "103-P": 0})
        self.assertEqual({key for key, row in rows.items() if row["fixed"]}, {"101-B", "101-P"})
        self.assertEqual(rows["102-B"]["durations"], [[a, 60], [b, 60]])
        self.assertEqual(rows["103-B"]["durations"], [[b, 60]])
        self.assertEqual(sorted(snapshot["problem"]["deadlines"].values()), [90, 150, 210])
        self.assertEqual(snapshot["problem"]["blocked"], [[a, 60, 150]])
        self.assertEqual(sorted(snapshot["problem"]["windows"]),
                         sorted([[key, 0, 240] for key in (a, b, pack)]))

    def test_own_booking_is_removed_and_foreign_booking_is_kept(self):
        self.env["resource.calendar.leaves"].create({
            "name": "Sample run", "resource_id": self.centers["b"].resource_id.id,
            "calendar_id": self.centers["b"].resource_calendar_id.id, "time_type": "other",
            "date_from": self.at("11:05"), "date_to": self.at("11:20")})
        blocked = self.capture(self.scenario())["problem"]["blocked"]
        b = f"wc:{self.centers['b'].id:08d}"
        # Rounded outwards. A foreign booking never becomes shorter.
        self.assertEqual([row for row in blocked if row[0] == b], [[b, 180, 210]])

    def test_partial_selection_extends_to_whole_orders(self):
        scenario = self.env["shift.rescue.scenario"].with_user(self.planner).create({
            "reason": "x", "horizon_start": self.at("08:00"), "horizon_end": self.at("12:00"),
            "line_ids": [Command.create({"workorder_id": self.work["102-B"].id})]})
        snapshot = self.capture(scenario)
        rows = self.rows(snapshot)
        self.assertEqual(set(rows), {"102-B", "102-P"})
        self.assertTrue(rows["102-P"]["fixed"])
        # The other orders stay visible as occupied time.
        self.assertEqual(len(snapshot["problem"]["blocked"]), 4)

    def test_alternative_duration_uses_station_efficiency(self):
        self.centers["b"].time_efficiency = 50
        rows = self.rows(self.capture(self.scenario()))
        self.assertEqual(dict(rows["102-B"]["durations"])[f"wc:{self.centers['b'].id:08d}"], 120)

    def test_off_grid_alternative_is_not_offered(self):
        self.centers["b"].time_efficiency = 90  # 66.67 minutes
        rows = self.rows(self.capture(self.scenario()))
        self.assertEqual(len(rows["102-B"]["durations"]), 1)

    def test_calendar_break_and_window(self):
        calendar = self.centers["pack"].resource_calendar_id
        calendar.attendance_ids = [Command.clear()] + [Command.create({
            "name": str(first), "dayofweek": str(day), "hour_from": first, "hour_to": last,
            "day_period": "morning"}) for day in range(5) for first, last in ((8, 10.75), (11, 12))]
        snapshot = self.capture(self.scenario())
        pack = f"wc:{self.centers['pack'].id:08d}"
        self.assertEqual([row for row in snapshot["problem"]["windows"] if row[0] == pack],
                         [[pack, 0, 165], [pack, 180, 240]])

    def test_operation_crossing_a_break_is_refused(self):
        self.work["103-B"].with_context(bypass_duration_calculation=True).write({
            "date_start": self.at("09:00"), "date_finished": self.at("10:15")})
        self.refuse("cross a break")

    def test_off_grid_is_refused(self):
        self.work["103-P"].write({"date_start": self.at("10:35"), "date_finished": self.at("11:05"),
                                  "duration_expected": 30})
        self.refuse("15-minute grid")

    def test_missing_inputs_are_refused(self):
        self.orders["103"].date_deadline = False
        self.refuse("no deadline")

    def test_overdue_order_can_still_be_planned(self):
        """An order that was late before the stop must not block the recovery of the others."""
        self.orders["103"].date_deadline = self.at("06:00")
        scenario = self.scenario()
        self.assertEqual(self.due(self.capture(scenario), "103"), -120)
        run = self.simulate(scenario)
        self.assertEqual(run.status, "done", run.error)
        option = self.option(run, 3)
        self.assertEqual((option.status, option.late_orders), ("optimal", 1))
        page = scenario.get_workspace()["run"]["candidates"]
        order = f"mo:{self.orders['103'].id:08d}"
        shown = next(row for row in page if row["id"] == option.id)["orders"][order]
        self.assertEqual((shown["risk"], shown["late_minutes"]), ("late", -shown["slack"]))
        self.assertGreater(shown["late_minutes"], 120)

    def test_deadline_with_seconds_is_accepted(self):
        """Odoo copies the second at which a sales order was confirmed into the deadline."""
        exact = self.due(self.capture(self.scenario()), "102")
        self.orders["102"].date_deadline += timedelta(seconds=42)
        self.assertEqual(self.due(self.capture(self.scenario()), "102"), exact)

    def due(self, snapshot, order):
        return snapshot["problem"]["deadlines"][f"mo:{self.orders[order].id:08d}"]

    def test_unplanned_order_is_refused(self):
        self.orders["103"].button_unplan()
        self.refuse("not planned yet")

    def test_material_without_supply_is_refused(self):
        self.orders["102"].move_raw_ids.product_id.stock_move_ids.filtered(
            lambda move: move.picking_id).picking_id.action_cancel()
        self.refuse("no dated supply")

    def test_material_date_moves_the_release(self):
        receipt = self.case.find("receipt_102_b1")
        receipt.move_ids.date = self.at("09:20")
        self.assertEqual(self.rows(self.capture(self.scenario()))["102-B"]["release"], 90)

    def test_closed_and_canceled_work_is_refused(self):
        scenario = self.scenario()
        self.work["101-B"].button_start()
        self.work["101-B"].button_finish()
        self.refuse("finished or cancelled", scenario)
        self.orders["103"].action_cancel()
        self.refuse("finished or cancelled", scenario)

    def test_dependency_cycle_is_refused(self):
        with self.assertRaisesRegex(UserError, "cyclic"):
            self.work["102-B"].blocked_by_workorder_ids = [Command.link(self.work["102-P"].id)]

    def test_partial_existing_time_off_is_refused(self):
        self.env["resource.calendar.leaves"].create({
            "name": "Repair", "resource_id": self.centers["a"].resource_id.id,
            "calendar_id": self.centers["a"].resource_calendar_id.id, "time_type": "leave",
            "date_from": self.at("09:00"), "date_to": self.at("09:30")})
        self.refuse("already has time off")

    def test_window_must_contain_the_work(self):
        scenario = self.scenario()
        scenario.horizon_end = self.at("10:45")
        self.refuse("outside the planning window", scenario)

    def test_station_without_calendar_is_refused(self):
        self.centers["pack"].resource_calendar_id = False
        self.refuse("fixed working calendar")


@tagged("post_install", "-at_install")
class TestClock(RescueCase):
    def test_rounding_directions(self):
        clock = Clock(datetime(2027, 3, 1, 7, 0), 15)
        self.assertEqual(clock.up(datetime(2027, 3, 1, 7, 1)), 15)
        self.assertEqual(clock.down(datetime(2027, 3, 1, 7, 14)), 0)
        self.assertEqual(clock.up(datetime(2027, 3, 1, 7, 15)), 15)
        self.assertEqual(clock.up(datetime(2027, 3, 1, 6, 50)), 0)
        self.assertIsNone(clock.exact(datetime(2027, 3, 1, 7, 7)))

    def test_daylight_saving_night_has_five_working_hours(self):
        """28 March 2027, Brussels: 02:00 becomes 03:00."""
        calendar = self.env["resource.calendar"].create({
            "name": "Night", "tz": "Europe/Brussels", "attendance_ids": [Command.clear(),
                Command.create({"name": "Night", "dayofweek": "6", "hour_from": 0, "hour_to": 6,
                                "day_period": "morning"})]})
        center = self.env["mrp.workcenter"].create(
            {"name": "Night", "resource_calendar_id": calendar.id})
        zone = timezone("Europe/Brussels")
        start = zone.localize(datetime(2027, 3, 28)).astimezone(UTC).replace(tzinfo=None)
        clock = Clock(start, 15)
        windows, _busy = self.env["shift.rescue.adapter"]._occupancy(
            center, clock, 480, self.env["resource.calendar.leaves"])
        self.assertEqual(windows, [[0, 300]])

    def test_summer_and_winter_use_different_offsets(self):
        summer = ReferenceCase(self.env, datetime(2027, 7, 5).date())
        winter = ReferenceCase(self.env, datetime(2027, 1, 4).date())
        self.assertEqual(summer.at("08:00").hour, 6)
        self.assertEqual(winter.at("08:00").hour, 7)

    def test_next_day_is_available_in_a_longer_window(self):
        scenario = self.scenario()
        scenario.horizon_end = self.at("12:00") + timedelta(days=1)
        run = self.simulate(scenario)
        self.assertEqual(len([w for w in run.snapshot["problem"]["windows"]
                              if w[0] == f"wc:{self.centers['a'].id:08d}"]), 2)
        self.assertEqual(self.metrics(self.option(run, 3)), ("optimal", 0, 0, 3))
        self.assertTrue(future_weekday().weekday() == 0)
