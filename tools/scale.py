"""Count queries and time for the Odoo side of a recovery, on a disposable copy."""
import argparse
import json
import sys
import time

from odoo_env import environment, setup

PARSER = argparse.ArgumentParser()
PARSER.add_argument("--orders", type=int, nargs="+", default=[8])
PARSER.add_argument("--limit", type=int, default=12)
PARSER.add_argument("--seconds", type=int, default=20)
ARGS = setup(PARSER)
if not ARGS.database.startswith("shiftrescue_scale"):
    sys.exit("Refusing to run outside a disposable database")

from datetime import date, timedelta  # noqa: E402

from odoo import fields  # noqa: E402
from odoo.addons.shift_rescue.factory import PrintShop  # noqa: E402
from odoo.addons.shift_rescue.models.run import internal  # noqa: E402

FIRST_DAY = date.today() + timedelta(days=14 - date.today().weekday())


def measured(env, rows, name, call):
    """Run one step on a cold cache and note its time and queries."""
    env.invalidate_all()
    count, started = env.cr.sql_log_count, time.perf_counter()
    answer = call()
    env.flush_all()
    rows[name] = {"ms": round(1000 * (time.perf_counter() - started)),
                  "queries": env.cr.sql_log_count - count}
    return answer


def recover(env, scenario, rows):
    """One recovery, from the snapshot to the native apply."""
    admin = env.ref("base.user_admin").id
    measured(env, rows, "snapshot", lambda: env["shift.rescue.adapter"]._capture(scenario))
    measured(env, rows, "request comparison", scenario.action_simulate)
    run = scenario.run_id
    internal(run).write({"status": "running", "started_at": fields.Datetime.now()})
    measured(env, rows, "background search", run._process)
    payload = measured(env, rows, "open workspace", scenario.get_workspace)
    rows["payload"] = {"kB": round(len(json.dumps(payload)) / 1024)}
    rows["result"] = [[c.kind, c.change_limit, c.status, c.late_orders, c.late_minutes, c.changes,
                       c.elapsed_ms] for c in run.candidate_ids]
    option = max((c for c in run.candidate_ids if c.plan and c.kind == "search"),
                 key=lambda c: (-c.late_orders, -c.late_minutes))
    scenario.action_submit(option.id)
    # The second person of the approval, without a second login.
    internal(scenario).write({"submitted_by_id": admin, "state": "submitted"})
    env.cr.execute("UPDATE shift_rescue_run SET requested_by_id = %s WHERE id = %s",
                   [admin, run.id])
    measured(env, rows, "approve", lambda: scenario.action_approve(option.digest))
    env.cr.commit()
    answer = measured(env, rows, "apply", scenario.action_apply)
    rows["apply"] |= {"status": answer["status"], "moved": option.changes}


def main():
    with environment(ARGS.database) as env:
        env.user.group_ids += (env.ref("shift_rescue.group_planner")
                               + env.ref("shift_rescue.group_supervisor"))
    for index, orders in enumerate(ARGS.orders):
        rows = {}
        with environment(ARGS.database) as env:
            shop = PrintShop(env, FIRST_DAY + timedelta(days=28 * index), orders, orders,
                             module=f"__scale_{orders}__", prefix=f"S{orders}").build()
            scenario = env["shift.rescue.scenario"].create({
                **shop.scenario_values(), "max_changes": ARGS.limit, "time_limit": ARGS.seconds})
            env.cr.commit()
            try:
                recover(env, scenario, rows)
            except Exception as error:  # noqa: BLE001 - reported as the measurement.
                rows["error"] = f"{type(error).__name__}: {error}"
                env.cr.rollback()
        print("SCALE " + json.dumps({"orders": orders, "operations": 4 * orders, **rows}), flush=True)


if __name__ == "__main__":
    main()
