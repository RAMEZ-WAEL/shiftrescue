"""S05, S06 and the single-transaction part of S07."""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.shift_rescue.models.native import ShiftRescueNative

from .common import RescueCase


@tagged("post_install", "-at_install")
class TestApply(RescueCase):
    def booking(self, center, start, end, kind="other"):
        return self.env["resource.calendar.leaves"].create({
            "name": "Outside", "resource_id": self.centers[center].resource_id.id,
            "calendar_id": self.centers[center].resource_calendar_id.id, "time_type": kind,
            "date_from": self.at(start), "date_to": self.at(end)})

    def assert_slot(self, key, center, start, end):
        work = self.work[key]
        self.assertEqual((work.workcenter_id, work.date_start, work.date_finished),
                         (self.centers[center], self.at(start), self.at(end)), key)
        self.assertEqual((work.leave_id.resource_id, work.leave_id.date_from, work.leave_id.date_to),
                         (self.centers[center].resource_id, self.at(start), self.at(end)), key)

    def test_apply_writes_exactly_the_approved_plan(self):
        other = self.booking("b", "11:30", "12:00")
        bookings = {key: work.leave_id for key, work in self.work.items()}
        before = self.native_state()
        review = self.approved(3)
        self.assertEqual(self.native_state(), before, "Approval must not change Odoo")
        self.assertEqual(review.action_apply()["status"], "applied")
        self.env.flush_all()
        self.env.invalidate_all()
        for key, slot in {
                "101-B": ("a", "08:00", "09:00"), "101-P": ("pack", "09:00", "09:30"),
                "102-B": ("b", "09:00", "10:00"), "102-P": ("pack", "10:00", "10:30"),
                "103-B": ("b", "10:00", "11:00"), "103-P": ("pack", "11:00", "11:30")}.items():
            self.assert_slot(key, *slot)
            self.assertEqual(self.work[key].leave_id, bookings[key], "The booking is reused")
        for number, start, end, due in (("101", "08:00", "09:30", "09:30"),
                                        ("102", "09:00", "10:30", "10:30"),
                                        ("103", "10:00", "11:30", "11:30")):
            order = self.orders[number]
            self.assertEqual((order.date_start, order.date_finished, order.date_deadline),
                             (self.at(start), self.at(end), self.at(due)))
        after = self.native_state()
        for name in ("lines", "stock"):
            self.assertEqual(after[name], before[name])
        for name in ("state", "quantity", "product_uom_qty"):
            self.assertEqual([m[name] for m in after["moves"]], [m[name] for m in before["moves"]])
        for name in ("state", "reservation_state", "product_qty", "qty_producing"):
            self.assertEqual([m[name] for m in after["orders"]], [m[name] for m in before["orders"]])
        self.assertEqual((other.date_from, other.date_to), (self.at("11:30"), self.at("12:00")))
        self.assertFalse(any(self.work["102-B"]._get_conflicted_workorder_ids().values()))

    def test_outage_becomes_native_time_off_once(self):
        review = self.approved(3)
        review.action_apply()
        off = self.env["resource.calendar.leaves"].search([
            ("resource_id", "=", self.centers["a"].resource_id.id), ("time_type", "=", "leave")])
        self.assertEqual((off.date_from, off.date_to), (self.at("09:00"), self.at("10:30")))
        self.assertEqual(review.result["outage_booking_id"], off.id)
        # Odoo's own planner now skips the outage.
        first, _last = self.centers["a"]._get_first_available_slot(self.at("09:00"), 30)
        self.assertEqual(first, self.at("10:30"))

    def test_existing_time_off_is_reused(self):
        off = self.booking("a", "09:00", "10:30", "leave")
        review = self.approved(3)
        review.action_apply()
        self.assertEqual(review.result["outage_booking_id"], off.id)
        self.assertEqual(self.env["resource.calendar.leaves"].search_count([
            ("resource_id", "=", self.centers["a"].resource_id.id), ("time_type", "=", "leave")]), 1)

    def test_repeated_apply_returns_the_result(self):
        review = self.approved(3)
        review.action_apply()
        before, events = self.native_state(), len(review.event_ids)
        again = review.action_apply()
        self.assertEqual((again["status"], again["repeated"]), ("applied", True))
        self.assertEqual(self.native_state(), before)
        self.assertEqual(len(review.event_ids), events)

    def assert_refused_as_stale(self, review, text):
        before = self.native_state()
        answer = review.action_apply()
        self.assertEqual(answer["status"], "stale")
        self.assertRegex(answer["message"], text)
        self.assertEqual(review.state, "stale")
        self.assertEqual(self.native_state(), before)

    def test_stale_after_a_work_order_starts(self):
        review = self.approved(3)
        self.work["101-B"].button_start()
        self.assert_refused_as_stale(review, "NB/101 - Bind has started")
        self.assertEqual(review.get_workspace()["scenario"]["changes"], ["NB/101 - Bind has started."])
        # The planner can go on with the orders that have not started.
        action = review.with_user(self.planner).action_revise()
        revision = self.env["shift.rescue.scenario"].browse(action["params"]["scenario_id"])
        self.assertEqual(revision.line_ids.production_id, self.orders["102"] | self.orders["103"])
        run = self.simulate(revision.with_user(self.planner))
        self.assertEqual(self.metrics(self.option(run, 3)), ("optimal", 0, 0, 3))

    def test_stale_after_an_outside_booking(self):
        review = self.approved(3)
        self.booking("b", "10:00", "10:30")
        self.assert_refused_as_stale(review, "booking or time off changed")

    def test_stale_after_deadline_material_calendar_or_quantity_change(self):
        for change, text in (
                (lambda: self.orders["103"].write({"date_deadline": self.at("11:00")}), "deadline"),
                (lambda: self.case.find("receipt_103_b1").move_ids.write(
                    {"date": self.at("09:30")}), "material date"),
                (lambda: self.centers["pack"].resource_calendar_id.attendance_ids.write(
                    {"hour_to": 11.5}), "Working hours"),
                (lambda: self.work["103-B"].write(
                    {"date_start": self.at("10:00"), "date_finished": self.at("11:00")}),
                 "NB/103 - Bind was rescheduled"),
                (lambda: self.centers["b"].write({"time_efficiency": 50}), "options of NB/102")):
            with self.subTest(text=text):
                savepoint = self.env.cr.savepoint(flush=True)
                review = self.approved(3)
                change()
                self.assert_refused_as_stale(review, text)
                savepoint.close(rollback=True)
                self.env.invalidate_all()

    def test_stale_at_approval(self):
        scenario = self.scenario()
        candidate = self.option(self.simulate(scenario), 3)
        scenario.action_submit(candidate.id)
        self.booking("b", "10:00", "10:30")
        answer = scenario.with_user(self.supervisor).action_approve(candidate.digest)
        self.assertEqual((answer["status"], scenario.state), ("stale", "stale"))

    def test_stale_when_the_start_has_passed(self):
        review = self.approved(3)
        with patch.object(fields.Datetime, "now", return_value=self.at("09:30")):
            self.assert_refused_as_stale(review, "already passed")

    def test_started_order_is_kept_fixed(self):
        """A started operation off the grid cannot be modelled, and says so."""
        self.work["101-B"].button_start()
        with self.assertRaisesRegex(UserError, "grid|planning window|occupies"):
            self.simulate(self.scenario())

    def test_failure_halfway_changes_nothing(self):
        review = self.approved(3)
        before = self.native_state()
        original, calls = ShiftRescueNative._move, []

        def fail_on_second(native, *args):
            calls.append(args)
            if len(calls) == 2:
                raise RuntimeError("private detail")
            return original(native, *args)
        with patch.object(type(self.env["shift.rescue.native"]), "_move", fail_on_second), \
                self.assertLogs("odoo.addons.shift_rescue.models.scenario", "ERROR"):
            answer = review.action_apply()
        self.assertEqual((len(calls), answer["status"], review.state), (2, "failed", "failed"))
        self.assertNotIn("private detail", answer["message"])
        self.assertEqual(self.native_state(), before)
        with self.assertRaisesRegex(UserError, "not available"):
            review.action_apply()

    def test_wrong_native_result_is_rolled_back(self):
        """Odoo storing another date than planned must undo everything."""
        review = self.approved(3)
        before = self.native_state()
        original = ShiftRescueNative._move

        def drift(native, workorder, center, start, end, minutes):
            return original(native, workorder, center, start + timedelta(minutes=15),
                            end + timedelta(minutes=15), minutes)
        with patch.object(type(self.env["shift.rescue.native"]), "_move", drift):
            answer = review.action_apply()
        self.assertEqual(answer["status"], "failed")
        self.assertIn("nothing was applied", answer["message"])
        self.assertEqual(self.native_state(), before)

    def test_correction_uses_a_new_reviewed_scenario(self):
        review = self.approved(2)
        review.action_apply()
        action = review.with_user(self.planner).action_revise()
        revision = self.env["shift.rescue.scenario"].browse(action["params"]["scenario_id"])
        self.assertEqual((revision.state, revision.revision_of_id), ("draft", review))
        run = self.simulate(revision.with_user(self.planner))
        # From the applied state, 102 on B at 09:00 needs three further changes.
        self.assertEqual(self.metrics(self.option(run, 0)), ("optimal", 1, 60, 0))
        self.assertEqual(self.metrics(self.option(run, 4)), ("optimal", 0, 0, 4))
        self.assertEqual(review.state, "applied")

    def test_audit_trail(self):
        review = self.approved(3)
        review.action_apply()
        events = review.event_ids.sorted("id")
        self.assertEqual(events.mapped("new_state"), [
            "draft", "queued", "simulated", "submitted", "approved", "applied"])
        self.assertEqual(events[-1].user_id, self.supervisor)
        self.assertEqual(events[-1].input_version, review.run_id.fingerprint)
        self.assertEqual(len(events[-1].details["operations"]), 6)
        self.assertEqual(sum(row["moved"] for row in events[-1].details["operations"]), 3)

    def test_viewer_cannot_apply(self):
        review = self.approved(3)
        with self.assertRaises(AccessError):
            review.with_user(self.viewer).action_apply()
