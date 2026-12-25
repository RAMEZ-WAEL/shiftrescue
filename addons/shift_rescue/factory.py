"""Build a larger synthetic print shop with native Odoo records.

Used by the demo seed, the scale checks and the tests. Not imported by the
running addon. All names, dates and quantities are invented.
"""
from datetime import timedelta
import random

from odoo import Command

from .reference import TZ, ReferenceCase

# station: (label, operation, speed in percent, shift)
STATIONS = {
    "print_1": ("Press 1", "Print", 100, "two"), "print_2": ("Press 2", "Print", 50, "two"),
    "fold_1": ("Folder 1", "Fold", 100, "two"), "fold_2": ("Folder 2", "Fold", 100, "one"),
    "bind_1": ("Binder 1", "Bind", 100, "two"), "bind_2": ("Binder 2", "Bind", 200, "one"),
    "pack_1": ("Packing line", "Pack", 100, "two"),
}
STAGES = (("Print", ("print_1", "print_2"), 60), ("Fold", ("fold_1", "fold_2"), 30),
          ("Bind", ("bind_1", "bind_2"), 60), ("Pack", ("pack_1",), 15))
SHIFTS = {"one": ((6, 14),), "two": ((6, 14), (14.5, 22))}
STEP = timedelta(minutes=15)


class PrintShop(ReferenceCase):
    """Orders of four operations, planned one after the other without overlaps."""

    def __init__(self, env, day, orders=8, seed=1, module="__shift_rescue_shop__", company=None,
                 prefix="JOB"):
        super().__init__(env, day, 1, module, company)
        self.count, self.random, self.prefix = orders, random.Random(seed), prefix

    def stations(self):
        calendars = {}
        for name, hours in SHIFTS.items():
            calendars[name], _new = self.ensure(f"calendar_{name}", "resource.calendar", {
                "name": f"Print shop, {name} shift{'s' if name == 'two' else ''}", "tz": TZ,
                "company_id": self.company.id,
                "attendance_ids": [Command.clear()] + [Command.create({
                    "name": f"Shift {index + 1}", "dayofweek": str(day), "hour_from": start,
                    "hour_to": end, "day_period": "morning" if start < 12 else "afternoon"})
                    for day in range(6) for index, (start, end) in enumerate(hours)]})
        centers = {}
        for key, (label, _stage, speed, shift) in STATIONS.items():
            centers[key], _new = self.ensure(f"center_{key}", "mrp.workcenter", {
                "name": label, "code": key.upper(), "time_efficiency": speed,
                "resource_calendar_id": calendars[shift].id, "company_id": self.company.id})
        for _name, keys, _minutes in STAGES:
            for key in keys:
                others = [centers[other].id for other in keys if other != key]
                if others and not centers[key].alternative_workcenter_ids:
                    centers[key].alternative_workcenter_ids = [Command.set(others)]
        return centers

    def _bom(self, blocks):
        """One product per job length, so quantities stay simple."""
        uom = self.env.ref("uom.product_uom_unit").id
        product, _new = self.ensure(f"book_{blocks}", "product.product", {
            "name": f"Workbook, {blocks * 32} pages", "type": "consu", "is_storable": True,
            "uom_id": uom})
        paper, _new = self.ensure("paper", "product.product", {
            "name": "Paper, B1 sheets", "type": "consu", "is_storable": True, "uom_id": uom})
        bom, new = self.ensure(f"bom_{blocks}", "mrp.bom", {
            "product_tmpl_id": product.product_tmpl_id.id, "product_qty": 1,
            "company_id": self.company.id, "allow_operation_dependencies": True,
            "operation_ids": [Command.create({
                "name": name, "sequence": 10 * index, "time_mode": "manual",
                "time_cycle_manual": minutes * (blocks if name in ("Print", "Bind") else 1),
                "workcenter_id": self.centers[keys[0]].id})
                for index, (name, keys, minutes) in enumerate(STAGES, 1)]})
        if new:
            steps = bom.operation_ids.sorted("sequence")
            for before, after in zip(steps, steps[1:], strict=False):
                after.blocked_by_operation_ids = [Command.link(before.id)]
            bom.bom_line_ids = [Command.create({
                "product_id": paper.id, "product_qty": 1, "operation_id": steps[0].id})]
        return product, paper, bom

    def build(self):
        self.centers = self.stations()
        self.work, self.orders = {}, {}
        paper = self._bom(1)[1]
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.company.id)], limit=1)
        stock, new = self.ensure("paper_stock", "stock.quant", {
            "product_id": paper.id, "location_id": warehouse.lot_stock_id.id,
            "inventory_quantity": 10000})
        if new:
            stock.action_apply_inventory()
        free = {}
        for index in range(self.count):
            blocks = self.random.choice((1, 1, 2))
            margin = self.random.choice((45, 90, 180, 360))
            self._job(index, blocks, margin, free)
        return self

    def _job(self, index, blocks, margin, free):
        product, _paper, bom = self._bom(blocks)
        order, new = self.ensure(f"job_{index:03d}", "mrp.production", {
            "name": f"{self.prefix}/{index + 1:03d}", "product_id": product.id, "bom_id": bom.id,
            "product_qty": 1, "company_id": self.company.id, "date_start": self.at("06:00")})
        works = order.workorder_ids.sorted("sequence")
        if new:
            order.action_confirm()
            order.action_assign()
            works = order.workorder_ids.sorted("sequence")
            ready = self.at("06:00")
            for work, (_name, keys, _minutes) in zip(works, STAGES, strict=True):
                options = [self._slot(self.centers[key], work, max(ready, free.get(key, ready)))
                           + (key,) for key in keys]
                end, start, minutes, key = min(options)
                work.write({"workcenter_id": self.centers[key].id, "date_start": start,
                            "date_finished": end, "duration_expected": minutes})
                free[key] = ready = end
            order.date_deadline = ready + timedelta(minutes=margin)
        self.orders[index] = order
        for work, (name, _keys, _minutes) in zip(works, STAGES, strict=True):
            self.work[f"{index + 1:03d}-{name}"] = work

    def _slot(self, center, work, ready):
        """First slot of the right length inside one shift."""
        minutes = round(work.duration_expected if work.workcenter_id == center
                        else work._get_duration_expected(alternative_workcenter=center))
        length = timedelta(minutes=minutes)
        hours = SHIFTS["one" if center.resource_calendar_id == self.find("calendar_one") else "two"]
        start = ready
        while True:
            local = start - self.at("00:00")
            day, inside = divmod(local.total_seconds() / 3600, 24)
            weekday = (self.day + timedelta(days=int(day))).weekday()
            if weekday < 6 and any(first <= inside and inside + minutes / 60 <= last
                                   for first, last in hours):
                return start + length, start, minutes
            start += STEP

    def scenario_values(self, stops=(("bind_1", "08:00", "12:00"),), days=None, reason=None,
                        locked=()):
        last = max(work.date_finished for work in self.work.values())
        end = self.at("00:00") + timedelta(days=days or (last - self.at("00:00")).days + 2)
        values = {
            "reason": reason or "Unplanned stop", "horizon_start": self.at("06:00"),
            "horizon_end": end, "max_changes": 24, "time_limit": 60,
            "line_ids": [Command.create({"workorder_id": work.id, "locked": key in locked})
                         for key, work in self.work.items()]}
        for index, (key, start, finish) in enumerate(stops):
            period = {"workcenter_id": self.centers[key].id}
            if index:
                values.setdefault("period_ids", []).append(Command.create({
                    **period, "kind": "stop", "date_start": self.at(start),
                    "date_end": self.at(finish)}))
            else:
                values.update(period, outage_start=self.at(start), outage_end=self.at(finish))
        return values
