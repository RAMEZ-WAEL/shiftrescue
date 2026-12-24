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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--incident", action="store_true",
                        help="open a fresh draft, on new orders when the last ones were used")
    args = setup(parser)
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
