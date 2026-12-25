{
    "name": "ShiftRescue",
    "summary": "Compare, approve and apply bounded recovery plans after a work center outage",
    "version": "19.0.3.0.1",
    "category": "Supply Chain/Manufacturing",
    "author": "Ramez Wael",
    "license": "Other proprietary",
    "depends": ["mrp"],
    "data": [
        "security/security.xml",
        "security/ir.model.access.csv",
        "data/data.xml",
        "views/impact_wizard.xml",
        "views/scenario.xml",
        "report/handover.xml",
    ],
    "assets": {
        "web.assets_backend": ["shift_rescue/static/src/**/*"],
    },
    "uninstall_hook": "uninstall_hook",
    "installable": True,
    "application": True,
}
