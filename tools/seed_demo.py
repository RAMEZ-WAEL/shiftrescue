"""Create or reuse the synthetic notebook demo. Safe to run repeatedly."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path

from odoo_env import environment, setup

ROLES = {
    "planner": ("Pat Planner", ["shift_rescue.group_planner"]),
    "supervisor": ("Sam Supervisor", ["shift_rescue.group_supervisor"]),
    "viewer": ("Vic Viewer", ["shift_rescue.group_viewer"]),
    "operator": ("Oli Operator", ["mrp.group_mrp_user"]),
}


def people(case, passwords):
    from odoo import Command
    users = {}
    for login, (name, groups) in ROLES.items():
        users[login], _new = case.ensure(f"user_{login}", "res.users", {
            "name": name, "login": login, "password": passwords[login], "tz": "Europe/Brussels",
            "company_id": case.company.id, "company_ids": [Command.set(case.company.ids)],
            "group_ids": [Command.set([case.env.ref("base.group_user").id]
                                      + [case.env.ref(group).id for group in groups])]})
    if not case.find("admin_ready"):
        admin = case.env.ref("base.user_admin")
        admin.write({"password": passwords["admin"], "tz": "Europe/Brussels"})
        case.ensure("admin_ready", "res.partner.category", {"name": "ShiftRescue demo"})
    return users


def settings(env):
    """Work orders and their dependencies are optional Manufacturing features."""
    wanted = {"group_mrp_routings": True, "group_mrp_workorder_dependencies": True}
    current = env["res.config.settings"].default_get(list(wanted))
    if any(not current.get(name) for name in wanted):
        env["res.config.settings"].create(wanted).execute()


def latest_batch(env):
    names = env["ir.model.data"].search(
        [("module", "=", "__shift_rescue_demo__"), ("name", "=like", "order\\_101\\_b%")]
    ).mapped("name")
    return max((int(name.rsplit("_b", 1)[1]) for name in names), default=0)


def next_weekday(day):
    while day.weekday() > 4:
        day += timedelta(days=1)
    return day


def shop_scenarios(shop):
    """Named drafts on the same orders. Drafts never block each other."""
    from odoo import Command
    late = max(shop.orders.values(), key=lambda order: order.date_deadline)
    tight = [key for key, work in shop.work.items()
             if work.production_id == late]

    def extra(values):
        values.setdefault("period_ids", []).append(Command.create({
            "kind": "extra", "workcenter_id": shop.centers["bind_2"].id,
            "date_start": shop.at("14:00"), "date_end": shop.at("22:00")}))
        return values
    return {
        "press_stop": shop.scenario_values(
            stops=(("print_1", "08:00", "12:00"),), reason="Press 1 stopped, roller damage"),
        "two_stops": shop.scenario_values(
            stops=(("bind_1", "09:00", "13:00"), ("fold_1", "07:00", "10:00")),
            reason="Power fault: Binder 1 and Folder 1 are down"),
        "locked_order": shop.scenario_values(
            stops=(("bind_2", "06:00", "14:00"),), locked=tight,
            reason="Binder 2 maintenance overruns, last order is promised"),
        "what_if_overtime": extra(shop.scenario_values(
            stops=(("bind_1", "06:00", "14:00"),),
            reason="Would a late shift on Binder 2 cover the stop of Binder 1?")),
    }


def print_shop(args):
    """A larger plant beside the notebook case. Repeating it changes nothing."""
    passwords = json.loads(Path("/run/credentials.json").read_text())
    with environment(args.database) as env:
        from odoo.addons.shift_rescue.factory import PrintShop
        settings(env)
        module = "__shift_rescue_shop__"
        marker = env["ir.model.data"].search(
            [("module", "=", module), ("name", "=", "job_000")], limit=1)
        if marker:  # Keep the plant as it is, whatever number was asked for.
            args.shop = env["ir.model.data"].search_count(
                [("module", "=", module), ("name", "=like", "job\\_%")])
        day = date.today() + timedelta(days=7 - date.today().weekday())
        from odoo.addons.shift_rescue.reference import ReferenceCase
        users = people(ReferenceCase(env, day), passwords)
        shop = PrintShop(env, day, args.shop, module=module).build()
        built = shop.created
        shop.env = shop.env(user=users["planner"].id)
        names = {}
        if not shop.find("scenario_press_stop"):
            for key, values in shop_scenarios(shop).items():
                names[key], _new = shop.ensure(f"scenario_{key}", "shift.rescue.scenario", values)
        else:
            for key in ("press_stop", "two_stops", "locked_order", "what_if_overtime"):
                names[key] = shop.find(f"scenario_{key}")
        summary = {
            "created": built, "orders": len(shop.orders), "workorders": len(shop.work),
            "scenarios": {key: row.id for key, row in names.items()},
            "scenario_id": names["press_stop"].id, "scenario": names["press_stop"].name,
            "path": f"/odoo/shift-rescue/{names['press_stop'].id}"}
    print("SEED " + json.dumps(summary))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--incident", action="store_true",
                        help="open a fresh draft, on new orders when the last ones were used")
    parser.add_argument("--shop", type=int, metavar="ORDERS",
                        help="build the print shop with this many orders of four operations")
    args = setup(parser)
    if args.shop:
        return print_shop(args)
    passwords = json.loads(Path("/run/credentials.json").read_text())
    with environment(args.database) as env:
        from odoo.addons.shift_rescue.reference import ReferenceCase
        settings(env)
        batch = latest_batch(env)
        first = next_weekday(date.today() + timedelta(days=2))
        if batch:
            order = env.ref(f"__shift_rescue_demo__.order_101_b{batch}")
            day = order.date_deadline.date()  # Starting work moves its dates, not the promise.
            scenario = env.ref(f"__shift_rescue_demo__.scenario_b{batch}")
            used = scenario.state not in ("draft", "queued", "simulated")
            if args.incident and (used or day <= date.today()):
                batch, day = batch + 1, next_weekday(max(first, day + timedelta(days=1)))
        else:
            batch, day = 1, first
        case = ReferenceCase(env, day, batch)
        users = people(case, passwords)
        case.build()
        planned = case.env(user=users["planner"].id)
        case.env = planned
        scenario, _new = case.ensure(
            f"scenario_b{batch}", "shift.rescue.scenario", case.scenario_values)
        summary = {
            "batch": batch, "day": str(day), "created": case.created,
            "scenario": scenario.name, "scenario_id": scenario.id, "state": scenario.state,
            "orders": {number: order.id for number, order in case.orders.items()},
            "workorders": len(case.work), "work": {k: w.id for k, w in case.work.items()},
            "centers": {key: center.id for key, center in case.centers.items()},
            "path": f"/odoo/shift-rescue/{scenario.id}",
        }
    print("SEED " + json.dumps(summary))


if __name__ == "__main__":
    main()
