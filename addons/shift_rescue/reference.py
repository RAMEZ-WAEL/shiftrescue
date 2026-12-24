"""Build the three-order notebook case with native Odoo records.

Used by the demo seed and by the tests. Not imported by the running addon.
Every record has a stable external id, so building twice changes nothing.
"""
from datetime import datetime, timedelta

from pytz import UTC, timezone

from odoo import Command

TZ = "Europe/Brussels"
# order: (component source, bind station, bind start, pack start, due), local time
ORDERS = {
    "101": ("stock", "a", "08:00", "09:00", "09:30"),
    "102": ("receipt", "a", "09:00", "10:00", "10:30"),
    "103": ("receipt", "b", "09:00", "10:30", "11:30"),
}
MATERIAL_AT = "09:00"
QUANTITY = 100


class ReferenceCase:
    def __init__(self, env, day, batch=1, module="__shift_rescue_demo__", company=None):
        self.company = company or env.company
        self.env = env(context={**env.context, "tracking_disable": True,
                                "allowed_company_ids": self.company.ids})
        self.day, self.batch, self.module = day, batch, module
        self.suffix = "" if batch == 1 else f"-{batch}"
        self.created = 0

    # -- helpers ---------------------------------------------------------------
    def at(self, clock):
        """Local wall time on the case day as naive UTC."""
        hour, minute = map(int, clock.split(":"))
        local = timezone(TZ).localize(
            datetime(self.day.year, self.day.month, self.day.day, hour, minute))
        return local.astimezone(UTC).replace(tzinfo=None)

    def find(self, name):
        row = self.env["ir.model.data"].sudo().search(
            [("module", "=", self.module), ("name", "=", name)], limit=1)
        return self.env[row.model].browse(row.res_id).exists() if row else None

    def ensure(self, name, model, values):
        record = self.find(name)
        if record:
            return record, False
        record = self.env[model].create(values() if callable(values) else values)
        self.env["ir.model.data"].sudo().search(
            [("module", "=", self.module), ("name", "=", name)]).unlink()
        self.env["ir.model.data"].sudo().create(
            {"module": self.module, "name": name, "model": model, "res_id": record.id,
             "noupdate": True})
        self.created += 1
        return record, True

    # -- shared resources --------------------------------------------------------
    def stations(self):
        calendar, _new = self.ensure("calendar", "resource.calendar", {
            "name": "Notebook morning shift", "tz": TZ, "company_id": self.company.id,
            "attendance_ids": [Command.clear()] + [Command.create({
                "name": "Morning", "dayofweek": str(day), "hour_from": 8, "hour_to": 12,
                "day_period": "morning"}) for day in range(5)]})
        centers = {}
        for key, label in (("a", "Binding A"), ("b", "Binding B"), ("pack", "Packing")):
            centers[key], _new = self.ensure(f"center_{key}", "mrp.workcenter", {
                "name": label, "code": f"NB-{key.upper()}", "resource_calendar_id": calendar.id,
                "company_id": self.company.id, "time_efficiency": 100})
        if centers["b"] not in centers["a"].alternative_workcenter_ids:
            centers["a"].alternative_workcenter_ids = [Command.link(centers["b"].id)]
        return centers

    def build(self):
        self.centers = self.stations()
        self.orders = {number: self._order(number, *spec) for number, spec in ORDERS.items()}
        self.work = {}
        for number, order in self.orders.items():
            bind, pack = order.workorder_ids.sorted("sequence")
            self.work[f"{number}-B"], self.work[f"{number}-P"] = bind, pack
        return self

    def _order(self, number, source, station, bind_at, pack_at, due):
        tag = f"{number}_b{self.batch}"
        uom = self.env.ref("uom.product_uom_unit").id
        product, _new = self.ensure(f"notebook_{tag}", "product.product", {
            "name": f"Notebook {number}{self.suffix}", "type": "consu", "is_storable": True,
            "uom_id": uom})
        paper, _new = self.ensure(f"paper_{tag}", "product.product", {
            "name": f"Paper block {number}{self.suffix}", "type": "consu", "is_storable": True,
            "uom_id": uom})
        bom, new = self.ensure(f"bom_{tag}", "mrp.bom", {
            "product_tmpl_id": product.product_tmpl_id.id, "product_qty": QUANTITY,
            "company_id": self.company.id, "allow_operation_dependencies": True,
            "operation_ids": [
                Command.create({"name": "Bind", "sequence": 10, "time_mode": "manual",
                                "time_cycle_manual": 60, "workcenter_id": self.centers[station].id,
                                "rescue_policy": "native" if number == "102" else "listed"}),
                Command.create({"name": "Pack", "sequence": 20, "time_mode": "manual",
                                "time_cycle_manual": 30,
                                "workcenter_id": self.centers["pack"].id})]})
        if new:
            bind, pack = bom.operation_ids.sorted("sequence")
            pack.blocked_by_operation_ids = [Command.link(bind.id)]
            bom.bom_line_ids = [Command.create({
                "product_id": paper.id, "product_qty": QUANTITY, "operation_id": bind.id})]
        self._supply(tag, paper, source)
        order, new = self.ensure(f"order_{tag}", "mrp.production", {
            "name": f"NB/{number}{self.suffix}", "product_id": product.id, "bom_id": bom.id,
            "product_qty": QUANTITY, "company_id": self.company.id,
            "date_start": self.at(bind_at), "date_deadline": self.at(due)})
        if new:
            order.action_confirm()
            order.action_assign()
            bind, pack = order.workorder_ids.sorted("sequence")
            for work, start, minutes in ((bind, bind_at, 60), (pack, pack_at, 30)):
                begin = self.at(start)
                work.write({"date_start": begin, "date_finished": begin + timedelta(minutes=minutes),
                            "duration_expected": minutes})
        return order

    def _supply(self, tag, paper, source):
        warehouse = self.env["stock.warehouse"].search(
            [("company_id", "=", self.company.id)], limit=1)
        if source == "stock":
            quant, new = self.ensure(f"stock_{tag}", "stock.quant", {
                "product_id": paper.id, "location_id": warehouse.lot_stock_id.id,
                "inventory_quantity": QUANTITY})
            if new:
                quant.action_apply_inventory()
            return
        arrival = self.at(MATERIAL_AT)
        receipt, new = self.ensure(f"receipt_{tag}", "stock.picking", {
            "picking_type_id": warehouse.in_type_id.id, "scheduled_date": arrival,
            "location_id": self.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": warehouse.lot_stock_id.id,
            "move_ids": [Command.create({
                "product_id": paper.id, "product_uom_qty": QUANTITY, "product_uom": paper.uom_id.id,
                "date": arrival, "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": warehouse.lot_stock_id.id})]})
        if new:
            receipt.action_confirm()

    # -- scenario ------------------------------------------------------------------
    def scenario_values(self, outage=("09:00", "10:30"), locked=("101",), reason=None):
        values = {
            "reason": reason or "Binding A stopped for a motor repair",
            "horizon_start": self.at("08:00"), "horizon_end": self.at("12:00"),
            "line_ids": [Command.create({"workorder_id": work.id,
                                         "locked": key.split("-")[0] in locked})
                         for key, work in self.work.items()]}
        if outage:
            values.update(workcenter_id=self.centers["a"].id,
                          outage_start=self.at(outage[0]), outage_end=self.at(outage[1]))
        return values
