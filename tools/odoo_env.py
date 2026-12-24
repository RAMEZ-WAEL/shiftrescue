"""Open an Odoo environment from a one-off container."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path

import odoo
from odoo.modules.registry import Registry
from odoo.tools import config


def setup(parser=None):
    """Parse --database and configure Odoo from the container environment."""
    parser = parser or argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    password = Path(os.environ["PASSWORD_FILE"]).read_text()
    config.parse_config(["-c", "/etc/odoo/odoo.conf", "-d", args.database,
                         "--db_host", os.environ["HOST"], "--db_user", os.environ["USER"],
                         "--db_password", password, "--log-level", "warn"], setup_logging=True)
    return args


@contextmanager
def environment(database, user=odoo.SUPERUSER_ID, context=None):
    """Commit on success, roll back on any error."""
    with Registry(database).cursor() as cr:
        env = odoo.api.Environment(cr, user, context or {})
        yield env
        env.flush_all()
