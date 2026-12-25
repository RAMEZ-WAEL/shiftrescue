# ShiftRescue

[![verify](https://github.com/RAMEZ-WAEL/shiftrescue/actions/workflows/ci.yml/badge.svg)](https://github.com/RAMEZ-WAEL/shiftrescue/actions/workflows/ci.yml)

**A binder stops for 90 minutes. How many operations have to move to keep every order on time?**

**[Try it in the browser](https://ramez-wael.github.io/shiftrescue/examples/ShiftRescue.html)** (no installation, saved results of the same engine) · [the case study](docs/case-study.md) · [what the tests prove](docs/verification.md)

ShiftRescue is an Odoo 19 Community addon for that decision. It reads planned work orders, compares recovery plans under a hard limit on changes, and lets a second person approve and apply one of them to the native schedule.

![A recovery from the work order list to the applied plan](docs/images/recovery.gif)

## The decision

Three notebook orders share two binders and one packing station. Binding A stops from 09:00 to 10:30. Order 101 is locked.

| Changes allowed | Late orders | Late minutes | What happens |
| ---: | ---: | ---: | --- |
| 0 or 1 | - | - | No plan exists |
| 2 | 1 | 60 | 102 waits for Binding B |
| 3 | 0 | 0 | 102 takes B at 09:00 and 103, which has slack, moves back |
| 4 | 0 | 0 | The fourth change is not needed |

The third change moves an order that the outage never touched. That is the trade-off the screen makes visible. Lock order 103 and the on-time option disappears.

![Comparison of recovery plans in Odoo](docs/images/compare.png)

These figures come from live Odoo records on synthetic data. They are not business savings.

## Run it

Requirements: Linux, Docker with Compose, Python 3.10 or later, 3 GiB of free memory.

```sh
make doctor       # check the machine
make demo         # install Odoo, seed three orders, print the address
make credentials  # show the generated demo logins
make incident     # open a fresh disruption
make shop         # add a print shop: 48 work orders, four prepared scenarios
make verify       # every check, including the browser journeys
make stop         # stop, and keep the demo database
```

The demo listens on the loopback address only, and Odoo has no internet access. [Installation](docs/installation.md) covers an existing server, updates and troubleshooting.

## Three-minute demo

1. Run `make incident` and sign in as `planner` at the printed address.
2. Choose **Compare schedules**. Select at most 2 changes, then 3. Read the reason next to each changed row.
3. Lock both operations of 103 and compare again. Unlock them and compare again.
4. Propose the three-change plan with a short reason.
5. Sign in as `supervisor`. Approve and apply. Open a work order from the result and check its dates.
6. Run `make incident` again, approve a plan, then start one of its work orders in Manufacturing. Apply now refuses and names the change. The schedule stays as it was.

| Refused because the inputs changed | Applied to native records |
| --- | --- |
| ![Stale refusal](docs/images/stale.png) | ![Applied result](docs/images/applied.png) |

The recording at the top is also available [as a video](docs/images/recovery.webm). Without Odoo, open [the browser demo](https://ramez-wael.github.io/shiftrescue/examples/ShiftRescue.html) or [the same file](examples/ShiftRescue.html) offline. It replays 40 saved results of the engine.

## What it does

- **Reads real inputs.** Slots, deadlines, also overdue ones, material dates, calendars, other bookings, started work and alternative stations come from Odoo.
- **Handles more than one problem at a time.** Several stations can stop. Locks, maintenance and material shortages count.
- **Explains itself.** Each move names the constraint that forced it. The page shows station load, the bottleneck and orders at risk.
- **Tries assumptions.** Extra working time can be tested as a [what-if](docs/images/whatif.png). Such a plan cannot be proposed, because the time is not in the calendar.
- **Says what is proven.** A plan is *proven best* or *best found, not proven*. A search that ran out of time is never reported as "no plan exists".
- **Applies all or nothing.** Changed inputs stop the apply. A failure halfway undoes every write. A repeated apply changes nothing.
- **Holds up against concurrent bookings.** Database triggers make other bookings wait for an open apply, and make an apply notice them.

| Two stops, twelve orders | The same page in Arabic |
| --- | --- |
| ![Orders at risk and station load](docs/images/load.png) | ![Right-to-left layout](docs/images/arabic.png) |

## Measured against the previous release

Release 19.0.2.0.0 used a branch and bound in Python. The current search adds Google OR-Tools CP-SAT for cases that one cannot finish. Both had the same time on one CPU.

| Operations, one stop | Limit | 19.0.2.0.0 | Current |
| ---: | ---: | --- | --- |
| 20 | 8 | 2 late, 45 min, not proven | 1 late, 15 min, proven |
| 32 | 8 | no answer | 1 late, 300 min, proven |
| 32 | 16 | 3 late, 150 min, not proven | 0 late, proven |
| 50, three stops | 20 | size not accepted | 2 late, 570 min, proven |
| 250, three stops | 30 | size not accepted | 3 late, 1530 min, not proven |

It needs about 100 MB more memory. At 100 and 250 operations the plans are valid but may be far from the best. [The benchmark](docs/benchmark.md) has every case, including the one that defeats both.

## Documentation

| Page | Content |
| --- | --- |
| [Case study](docs/case-study.md) | Four problems that changed the design |
| [Architecture](docs/architecture.md) | Components, data model, sequence, access |
| [Algorithm](docs/algorithm.md) | Model, objective, proofs, complexity, alternatives |
| [Benchmark](docs/benchmark.md) | Both engines, 6 to 250 operations |
| [Transactions and concurrency](docs/concurrency.md) | Protocol, tests, remaining boundary |
| [Installation](docs/installation.md) | Server setup, troubleshooting, dependency updates |
| [Verification](docs/verification.md) | Release checks and their results |
| [Research](docs/research.md) | Existing products and where this one stops |
| [Changelog](CHANGELOG.md) | What each release changed |

## Assumptions and limits

- One operation at a time per station. Durations are fixed per station and work does not cross a break. Setup time and operator capacity are not modelled.
- At most 250 open work orders in a window of up to 14 days, on a grid of 5 to 60 minutes. Without OR-Tools the limit is 32.
- Large, tight cases often end without a proof. See the benchmark.
- One comparison covers up to 13 change limits, and 5 above 50 operations. Each limit shares the search time.
- Proofs from CP-SAT are confirmed by a second search. That is strong evidence, not a certificate.
- Odoo allows a person to overbook a station after a plan was applied. ShiftRescue reports it and does not prevent it.
- Odoo already plans around dependencies, alternatives and time off. ShiftRescue does not replace that planner or a commercial scheduling product.
- Tested on synthetic data only. No factory has used it.

### No customer priorities

Every production order counts the same. There is no customer priority, no VIP weight and no maximum delay per order. The priority star of an Odoo manufacturing order is not read.

The search first minimizes the number of late orders, then the total late minutes. One order may therefore be very late so that the others are on time. A plan that is *proven best* is best by this order of goals. It is not a statement about which customer matters.

A planner who has to protect an order can:

- **Check the order list before proposing.** It names every late order and its delay.
- **Lock all operations of that order.** They keep their current slots, so its finish does not change. If the outage hits one of these slots, no plan exists.
- **Compare another change limit.** The late order can differ between limits.

Limits per order would need a new rule in both searches, the plan checker and the tests. That is future work, not a setting.

## Repository

| Path | Content |
| --- | --- |
| `addons/shift_rescue/engine` | Scheduling engine, no Odoo import |
| `addons/shift_rescue/models` | Snapshot adapter, lifecycle, guard, native apply |
| `addons/shift_rescue/static`, `report`, `i18n` | Owl workspace, printable handover, Arabic translation |
| `addons/shift_rescue/tests` | Tests inside Odoo |
| `tests` | Engine tests with an independent exhaustive oracle |
| `tests_browser` | Browser journeys |
| `tools` | Lifecycle, transactions, upgrade, scale, benchmark, packaging |

## How this was built


The design decisions, the measurements and the checks are written down in [docs](docs/), so you can judge the result yourself.

## Copyright

Copyright (c) 2026 Ramez Wael. All rights reserved. The code is published for viewing as a portfolio project. Odoo, PostgreSQL, OR-Tools and the test tools keep their own licenses and are not part of this repository.
