"""Remove the addon and prove that ordinary planning still works without it."""
import sys

from odoo_env import environment, setup

ARGS = setup()
if not ARGS.database.startswith("shiftrescue_"):
    sys.exit("Refusing to run outside a disposable database")

from odoo.modules.registry import Registry  # noqa: E402

LEFTOVERS = """
    SELECT (SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'shift_rescue%')
         + (SELECT count(*) FROM pg_proc WHERE proname LIKE 'shift_rescue%')
         + (SELECT count(*) FROM pg_class WHERE relname LIKE 'shift_rescue%' AND relkind = 'r')"""


def main():
    with environment(ARGS.database) as env:
        env.cr.execute(LEFTOVERS)
        assert env.cr.fetchone()[0] > 0, "There was nothing to remove"
        before = env["mrp.workorder"].search_count([])
        env["ir.module.module"].search([("name", "=", "shift_rescue")]).button_uninstall()
    Registry.new(ARGS.database, update_module=True)
    with environment(ARGS.database) as env:
        env.cr.execute(LEFTOVERS)
        assert env.cr.fetchone()[0] == 0, "Triggers, functions or tables were left behind"
        works = env["mrp.workorder"].search([("leave_id", "!=", False)], order="id")
        assert before == env["mrp.workorder"].search_count([]), "Work orders were lost"
        # Every native booking path writes the table that carried the triggers.
        order = works[0].production_id
        order.button_unplan()
        order.button_plan()
        assert all(work.leave_id for work in order.workorder_ids), "Planning no longer works"
    print("UNINSTALLED OK")


if __name__ == "__main__":
    main()
