# Existing products

Read on 24 December 2026.

## What ShiftRescue adds, and what exists already

- **Odoo itself** covers normal planning, alternative stations and calendars: [work center time off](https://www.odoo.com/documentation/19.0/applications/inventory_and_mrp/manufacturing/workflows/work_center_time_off.html), [work order dependencies](https://www.odoo.com/documentation/19.0/applications/inventory_and_mrp/manufacturing/advanced_configuration/work_order_dependencies.html) and the [planner in the code](https://github.com/odoo/odoo/blob/19.0/addons/mrp/models/mrp_workorder.py), which compares the finish on alternative stations. It has no limit on how many operations may move, and no comparison before the change.
- **The OCA** lists scheduling and multilevel MRP extensions in [OCA manufacture](https://github.com/OCA/manufacture).
- **Commercial schedulers** exist too. [An APS connector](https://apps.odoo.com/apps/modules/19.0/aps_connector) advertises scenario comparison and interactive scheduling. ShiftRescue covers one bounded decision and is not a replacement for such a product.
- **Research.** A [review of production rescheduling](https://www.mdpi.com/2227-7390/12/20/3176) discusses efficiency against stability after a disruption. The explicit limit on changes is a product choice made here. [Google's job shop example](https://developers.google.com/optimization/scheduling/job_shop) explains precedence and machine exclusion.

## Alternatives considered

| Candidate | Why not |
| --- | --- |
| Offline warehouse picking | [OCA Shopfloor](https://github.com/OCA/stock-logistics-shopfloor) already covers much of it |
| Migration and reconciliation toolkit | [OpenUpgrade](https://github.com/OCA/OpenUpgrade) is an established project |
| Recovery after a production stop | Chosen: scheduling constraints, a result that can be verified independently, and a clear decision for a person |
