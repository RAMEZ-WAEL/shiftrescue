from contextlib import contextmanager
from datetime import date, timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests import TransactionCase, new_test_user

from odoo.addons.shift_rescue.models.native import ShiftRescueNative
from odoo.addons.shift_rescue.models.run import internal
from odoo.addons.shift_rescue.reference import ReferenceCase


def future_weekday(weekday=0, weeks=3):
    today = date.today()
    return today + timedelta(days=(weekday - today.weekday()) % 7 + 7 * weeks)


@contextmanager
def same_transaction(native):
    yield native.env


class RescueCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # These tests share one uncommitted transaction, which no other transaction can
        # see. tools/transactions.py covers the comparison with a real second one.
        cls.startClassPatcher(patch.object(ShiftRescueNative, "_committed", same_transaction))
        cls.case = ReferenceCase(cls.env, future_weekday(), module="__rescue_test__").build()
        cls.work, cls.centers, cls.orders = cls.case.work, cls.case.centers, cls.case.orders
        cls.planner = new_test_user(cls.env, "t_planner", "shift_rescue.group_planner")
        cls.supervisor = new_test_user(cls.env, "t_supervisor", "shift_rescue.group_supervisor")
        cls.viewer = new_test_user(cls.env, "t_viewer", "shift_rescue.group_viewer")
        cls.operator = new_test_user(cls.env, "t_operator", "mrp.group_mrp_user")
        cls.env.flush_all()

    def at(self, clock):
        return self.case.at(clock)

    def scenario(self, user=None, **options):
        values = self.case.scenario_values(**options)
        return self.env["shift.rescue.scenario"].with_user(user or self.planner).create(values)

    def simulate(self, scenario):
        scenario.action_simulate()
        run = scenario.sudo().run_id
        internal(run).write({"status": "running", "started_at": fields.Datetime.now()})
        run._process()
        return run

    def option(self, run, limit, kind="search"):
        return run.candidate_ids.filtered(lambda c: c.kind == kind and (
            kind == "baseline" or c.change_limit == limit))

    def metrics(self, option):
        return (option.status, option.late_orders, option.late_minutes, option.changes)

    def local_plan(self, run, option):
        """Plan as {'102-B': ('Binding B', '09:00', '10:00')} for literal expectations."""
        from pytz import UTC, timezone
        origin = fields.Datetime.to_datetime(run.snapshot["origin"])
        names = {key: row["name"] for key, row in run.snapshot["labels"]["centers"].items()}
        ids = {f"wo:{work.id:08d}": label for label, work in self.work.items()}

        def local(minutes):
            moment = UTC.localize(origin + timedelta(minutes=minutes))
            return moment.astimezone(timezone("Europe/Brussels")).strftime("%H:%M")
        return {ids[key]: (names[center], local(start), local(end))
                for key, (center, start, end) in option.plan.items()}

    def approved(self, limit=3, **options):
        scenario = self.scenario(**options)
        run = self.simulate(scenario)
        candidate = self.option(run, limit)
        scenario.action_submit(candidate.id)
        review = scenario.with_user(self.supervisor)
        self.assertEqual(review.action_approve(candidate.digest)["status"], "approved")
        return review

    def native_state(self):
        """Every stored native value a preview or a refusal must not touch."""
        self.env.flush_all()
        self.env.invalidate_all()
        work = self.env["mrp.workorder"].search([], order="id")
        moves = self.env["stock.move"].search([], order="id")
        return {
            "work": work.read(["workcenter_id", "date_start", "date_finished", "state", "leave_id",
                               "duration_expected", "qty_produced", "write_date"]),
            "orders": self.env["mrp.production"].search([], order="id").read(
                ["date_start", "date_finished", "date_deadline", "state", "reservation_state",
                 "product_qty", "qty_producing", "write_date"]),
            "bookings": self.env["resource.calendar.leaves"].search([], order="id").read(
                ["resource_id", "calendar_id", "date_from", "date_to", "time_type", "write_date"]),
            "moves": moves.read(["state", "quantity", "product_uom_qty", "date", "write_date"]),
            "lines": moves.move_line_ids.sorted("id").read(["quantity", "write_date"]),
            "stock": self.env["stock.quant"].search([], order="id").read(
                ["quantity", "reserved_quantity", "write_date"]),
        }

    def second_company(self):
        company = self.env["res.company"].create({"name": "Second Plant"})
        self.env.user.company_ids = [Command.link(company.id)]
        case = ReferenceCase(self.env, self.case.day, module="__rescue_test_2__", company=company)
        return company, case.build()
