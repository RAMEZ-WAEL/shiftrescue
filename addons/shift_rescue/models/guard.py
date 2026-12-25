"""Coordinate a plan's apply with every other writer of station time.

Odoo runs at PostgreSQL REPEATABLE READ. A transaction keeps the view it had at
its first query, and Odoo itself allows two bookings to overlap. Three rules
close the gap between the last validation and the commit:

1. An apply *updates* the guard row of each of its stations.
2. Every write of station time takes a shared lock on the same row. Database
   triggers do this, so it also covers other modules and plain SQL. Shared locks
   do not block each other: ordinary bookings never wait for ordinary bookings.
3. Once it holds the guard, the apply compares its own view with a view that
   starts now. A booking that committed while it waited shows up there.

An apply therefore waits for open bookings and then sees them. A booking that
meets an open apply waits, and PostgreSQL then refuses its old view, so Odoo
restarts that request with the new schedule in sight.
"""
from psycopg2 import errors

from odoo import api, fields, models
from odoo.exceptions import LockError

WAIT = "4s"  # How long an apply waits for open bookings before it asks to retry.

# Which stations does a changed row concern? The first case that holds decides, so
# an ordinary booking is one index lookup.
STATIONS = {
    "resource_calendar_leaves": (
        ("{row}.resource_id IS NOT NULL", "r.id = {row}.resource_id"),
        ("{row}.calendar_id IS NOT NULL", "r.calendar_id = {row}.calendar_id"),
        ("true", "{row}.company_id IS NULL OR r.company_id IS NULL "
                 "OR r.company_id = {row}.company_id")),
    "resource_calendar_attendance": (("true", "r.calendar_id = {row}.calendar_id"),),
    "resource_calendar": (("true", "r.calendar_id = {row}.id"),),
    "resource_resource": (("true", "r.id = {row}.id"),),
}
# An edited name or colour does not concern the schedule.
COLUMNS = {
    "resource_calendar_leaves": (
        "resource_id", "calendar_id", "company_id", "date_from", "date_to", "time_type"),
    "resource_calendar_attendance": (
        "calendar_id", "hour_from", "hour_to", "dayofweek", "week_type", "date_from", "date_to",
        "day_period"),
    "resource_calendar": ("tz", "schedule_type", "two_weeks_calendar", "flexible_hours"),
    "resource_resource": ("calendar_id", "tz", "active"),
}


class ShiftRescueGuard(models.Model):
    _name = "shift.rescue.guard"
    _description = "ShiftRescue work center guard"

    workcenter_id = fields.Many2one("mrp.workcenter", required=True, ondelete="cascade")
    revision = fields.Integer(default=0, required=True)

    _center_unique = models.Constraint("unique(workcenter_id)", "One guard per work center.")

    def init(self):
        """Give every station its row and install the triggers. Safe to repeat."""
        cr = self.env.cr
        cr.execute("""
            INSERT INTO shift_rescue_guard (workcenter_id, revision)
            SELECT id, 0 FROM mrp_workcenter ON CONFLICT (workcenter_id) DO NOTHING""")
        for table, cases in STATIONS.items():
            cr.execute("SELECT column_name FROM information_schema.columns "
                       "WHERE table_schema = current_schema() AND table_name = %s", [table])
            known = {name for name, in cr.fetchall()}
            columns = [name for name in COLUMNS[table] if name in known]
            name = f"shift_rescue_{table}"
            changed = " OR ".join(f"OLD.{c} IS DISTINCT FROM NEW.{c}" for c in columns)

            def share(row, cases=cases):
                branches = [f"""{case.format(row=row)} THEN
                    PERFORM 1 FROM shift_rescue_guard g
                       JOIN mrp_workcenter w ON w.id = g.workcenter_id
                       JOIN resource_resource r ON r.id = w.resource_id
                      WHERE {concerns.format(row=row)}
                      ORDER BY g.workcenter_id FOR SHARE OF g;""" for case, concerns in cases]
                return f"IF {' ELSIF '.join(branches)} END IF;"
            # The table check keeps Odoo working if the addon was removed by hand.
            cr.execute(f"""
                CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $body$
                BEGIN
                    IF to_regclass('shift_rescue_guard') IS NULL THEN RETURN NULL; END IF;
                    IF TG_OP <> 'INSERT' THEN {share("OLD")} END IF;
                    IF TG_OP <> 'DELETE' THEN {share("NEW")} END IF;
                    RETURN NULL;
                END $body$;
                DROP TRIGGER IF EXISTS {name} ON {table};
                DROP TRIGGER IF EXISTS {name}_update ON {table};
                CREATE TRIGGER {name} AFTER INSERT OR DELETE ON {table}
                    FOR EACH ROW EXECUTE FUNCTION {name}();
                CREATE TRIGGER {name}_update AFTER UPDATE ON {table}
                    FOR EACH ROW WHEN ({changed}) EXECUTE FUNCTION {name}();""")

    @api.model
    def _uninstall(self):
        for table in STATIONS:
            name = f"shift_rescue_{table}"
            self.env.cr.execute(f"DROP FUNCTION IF EXISTS {name}() CASCADE")

    @api.model
    def _claim(self, center_ids):
        """Take the rows in id order, so overlapping plans cannot deadlock."""
        cr = self.env.cr
        try:
            with cr.savepoint(flush=False):
                cr.execute("SELECT set_config('lock_timeout', %s, true)", [WAIT])
                for center_id in sorted(center_ids):
                    cr.execute("""
                        INSERT INTO shift_rescue_guard (workcenter_id, revision) VALUES (%s, 1)
                        ON CONFLICT (workcenter_id)
                        DO UPDATE SET revision = shift_rescue_guard.revision + 1
                    """, (center_id,))
                cr.execute("SELECT set_config('lock_timeout', '0', true)")
        except errors.LockNotAvailable as error:
            raise LockError(self.env._("A station is being booked right now.")) from error
        self.invalidate_model()


class MrpWorkcenter(models.Model):
    _inherit = "mrp.workcenter"

    @api.model_create_multi
    def create(self, vals_list):
        centers = super().create(vals_list)
        self.env["shift.rescue.guard"].sudo().create(
            [{"workcenter_id": center.id} for center in centers])
        return centers
