"""S01 record fingerprints. Read-only. Used before and after lifecycle steps."""
import argparse
import hashlib
import json

from odoo_env import environment, setup

MODELS = {
    "mrp.production": ["name", "state", "date_start", "date_finished", "date_deadline",
                       "product_qty", "reservation_state"],
    "mrp.workorder": ["name", "state", "workcenter_id", "date_start", "date_finished", "leave_id",
                      "duration_expected"],
    "resource.calendar.leaves": ["resource_id", "date_from", "date_to", "time_type"],
    "stock.move": ["product_id", "state", "quantity", "date"],
    "stock.quant": ["product_id", "quantity", "reserved_quantity"],
    "shift.rescue.scenario": ["name", "state", "outage_start", "outage_end", "result"],
    "shift.rescue.run": ["number", "status", "fingerprint", "snapshot"],
    "shift.rescue.candidate": ["kind", "change_limit", "status", "plan", "digest"],
    "shift.rescue.event": ["new_state", "message", "input_version"],
    "mrp.workcenter": ["name"], "mrp.bom": ["product_qty"], "res.users": ["login"],
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exercise", action="store_true",
                        help="first run one full recovery, so there is history to preserve")
    args = setup(parser)
    with environment(args.database) as env:
        if args.exercise:
            exercise(env)
        env.flush_all()
        env.invalidate_all()
        result = {}
        for model, names in MODELS.items():
            rows = env[model].with_context(active_test=False).search([], order="id").read(names)
            text = json.dumps(rows, default=str, sort_keys=True)
            result[model] = [len(rows), hashlib.sha256(text.encode()).hexdigest()[:16]]
        version = env.ref("base.module_shift_rescue").latest_version
        demo = env["ir.module.module"].search_count([("demo", "=", True)])
    print("STATE " + json.dumps({"records": result, "version": version,
                                 "modules_with_demo_data": demo}))


def exercise(env):
    from odoo import fields
    from odoo.addons.shift_rescue.models.run import internal
    users = {name: env.ref(f"__shift_rescue_demo__.user_{name}") for name in
             ("planner", "supervisor")}
    scenario = env.ref("__shift_rescue_demo__.scenario_b1").with_user(users["planner"])
    scenario.action_simulate()
    run = scenario.sudo().run_id
    internal(run).write({"status": "running", "started_at": fields.Datetime.now()})
    run._process()
    best = run.candidate_ids.filtered(lambda c: c.kind == "search" and c.change_limit == 3)
    scenario.action_submit(best.id)
    review = scenario.with_user(users["supervisor"])
    assert review.action_approve(best.digest)["status"] == "approved"
    assert review.action_apply()["status"] == "applied"


if __name__ == "__main__":
    main()
