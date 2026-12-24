# Why ShiftRescue

Research snapshot dated 24 December 2026. These examples illustrate real requirements across employers. The sample is qualitative and includes different seniority levels. It does not estimate market share or imply that any vacancy is still open.

| Employer or posting | Evidence in the role | How to show it here |
| --- | --- | --- |
| [Morcom](https://morcom.in/careers/odoo-software-developer/) | Manufacturing, bills of materials, work orders, Python, Owl and database performance | Show real work centers, a production routing, the schedule and measured behavior |
| [REGERA](https://www.regera.tech/odoo-dev) | Production scheduling data, maintenance, manufacturing workflows and tests | Show one outage affecting specific jobs, plus a safe recovery and a denied attempt |
| [Octura Solutions, junior role](https://octurasolutions.com/careers/junior-odoo-developer) | Python and Owl development, database basics and automated Odoo tests | Walk through one method, its access checks, a regression test and a browser flow |
| [Aphid Consulting](https://www.aphidconsulting.ca/careers) | Backend, frontend, extensions and data changes | Demonstrate a working upgrade, Odoo navigation and persisted state |
| [HMG CR1 role via TecGurus](https://empleos.tecgurus.net/vacantes/detalles/desarrollador-odoo-erp) | Manufacturing customization, ORM and PostgreSQL | Explain the difference between machine availability and material readiness |

## Alternatives considered

| Candidate | Portfolio value | Decision for this third project |
| --- | --- | --- |
| Offline warehouse picking | Strong device UX, sync and inventory controls. [OCA Shopfloor](https://github.com/OCA/stock-logistics-shopfloor) offers a useful reference. | Consider later. The existing storefront project already tests event recovery and inventory. |
| Migration and reconciliation toolkit | Useful for data quality and cross-version correctness. [OpenUpgrade](https://github.com/OCA/OpenUpgrade) is an established ecosystem. | Strong backend case study. A short live demo would depend on multiple environments and focus more on engineering administrators. |
| Production disruption recovery | Adds manufacturing, scheduling constraints, independent verification, explainability and an interactive business decision. | Selected because it broadens the existing projects and can be demonstrated locally in a few clicks. |

## Scope relative to existing products

- [Odoo work center time off](https://www.odoo.com/documentation/19.0/applications/inventory_and_mrp/manufacturing/workflows/work_center_time_off.html), [work order dependencies](https://www.odoo.com/documentation/19.0/applications/inventory_and_mrp/manufacturing/advanced_configuration/work_order_dependencies.html) and the [19.0 work-order implementation](https://github.com/odoo/odoo/blob/19.0/addons/mrp/models/mrp_workorder.py) cover normal planning, alternatives and calendar logic. Inspect the matching installed revision. The native planner compares alternative finish dates. It also maintains booking records and parent order dates.
- [OCA manufacture](https://github.com/OCA/manufacture) lists scheduling and multilevel MRP extensions. [An existing commercial APS connector](https://apps.odoo.com/apps/modules/19.0/aps_connector) advertises scenario comparison and interactive scheduling. This is a portfolio implementation of a bounded decision with independent tests. Do not claim to have invented factory scheduling.
- [Multi-objective production rescheduling review](https://www.mdpi.com/2227-7390/12/20/3176) discusses efficiency and stability under disruption. The explicit change limit is our product choice. [Google's job shop example](https://developers.google.com/optimization/scheduling/job_shop) illustrates precedence and machine exclusion. The included Python engine is an independent, dependency-free implementation for small snapshots.
- [Odoo actions](https://www.odoo.com/documentation/19.0/developer/reference/backend/actions.html) describes the contextual action binding used for the first wizard. Verify the installed build before relying on any interface.
