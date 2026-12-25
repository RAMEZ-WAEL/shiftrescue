"""After an update from the previous release: read its history, then apply a new plan."""
from datetime import timedelta
import sys

from odoo_env import environment, setup

ARGS = setup()
if not ARGS.database.startswith("shiftrescue_"):
    sys.exit("Refusing to run outside a disposable database")

from odoo import fields  # noqa: E402
from odoo.addons.shift_rescue.models.run import internal  # noqa: E402
from odoo.addons.shift_rescue.reference import ReferenceCase  # noqa: E402


def main():
    with environment(ARGS.database) as env:
        old = env.ref("__shift_rescue_demo__.scenario_b1")
        page = old.get_workspace()
        assert page["scenario"]["state"] == "applied"
        assert [c["late_orders"] for c in page["run"]["candidates"]
                if c["kind"] == "search" and c["slots"]] == [1, 0, 0]
        guards = env["shift.rescue.guard"].search([])
        assert guards.workcenter_id == env["mrp.workcenter"].search([]), "A station has no guard"
        report = env["ir.actions.report"]._render_qweb_html(
            "shift_rescue.action_report_handover", old.ids)[0]
        assert old.name.encode() in report

        day = env.ref("__shift_rescue_demo__.order_101_b1").date_deadline.date() + timedelta(days=7)
        case = ReferenceCase(env, day, 2).build()
        users = {name: env.ref(f"__shift_rescue_demo__.user_{name}")
                 for name in ("planner", "supervisor")}
        scenario = env["shift.rescue.scenario"].with_user(users["planner"]).create(
            case.scenario_values())
        scenario.action_simulate()
        run = scenario.sudo().run_id
        internal(run).write({"status": "running", "started_at": fields.Datetime.now()})
        run._process()
        best = run.candidate_ids.filtered(lambda c: c.kind == "search" and c.change_limit == 3)
        scenario.action_submit(best.id)
        review = scenario.with_user(users["supervisor"])
        assert review.action_approve(best.digest)["status"] == "approved"
        env.cr.commit()
        assert review.action_apply()["status"] == "applied"
    print("UPGRADED OK")


if __name__ == "__main__":
    main()
