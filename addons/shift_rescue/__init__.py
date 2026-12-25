from . import impact_wizard, models


def uninstall_hook(env):
    """Database triggers are not removed by Odoo itself."""
    env["shift.rescue.guard"]._uninstall()
