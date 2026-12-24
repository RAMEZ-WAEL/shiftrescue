# ShiftRescue

**A binder stops for 90 minutes. How many operations have to move to keep every order on time?**

ShiftRescue is an Odoo 19 Community addon for that decision. It reads planned work orders, compares recovery plans under a hard limit on changes, and lets a second person approve and apply one of them to the native schedule.

![Comparison of recovery plans in Odoo](docs/images/compare.png)

## The decision

Three notebook orders share two binders and one packing station. Binding A stops from 09:00 to 10:30. Order 101 is locked.

| Changes allowed | Late orders | Late minutes | What happens |
| ---: | ---: | ---: | --- |
| 0 or 1 | - | - | No plan exists |
| 2 | 1 | 60 | 102 waits for Binding B |
| 3 | 0 | 0 | 102 takes B at 09:00 and 103, which has slack, moves back |
| 4 | 0 | 0 | The fourth change is not needed |

The third change moves an order that the outage never touched. That is the trade-off the screen makes visible. Lock order 103 and the on-time option disappears.

These figures come from live Odoo records on synthetic data. They are not business savings.

## Run it

Requirements: Linux, Docker with Compose, Python 3.10 or later, 3 GiB of free memory.

```sh
make doctor       # check the machine
make demo         # install Odoo, seed three orders, print the address
make credentials  # show the generated demo logins
make incident     # open a fresh disruption, on new orders if the last ones were used
make test         # Odoo, transaction and lifecycle tests on disposable databases
make verify       # everything, including the browser journey
make stop         # stop, and keep the demo database
```

The demo prefers port 38069 on the loopback address and takes the next free one if needed. Odoo and PostgreSQL sit on an internal network without internet access.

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

A [short silent recording](docs/images/recovery.webm) shows the recovery from the work order list to the applied plan. Without Odoo, open [the offline reference demo](examples/ShiftRescue.html). It replays saved results of the same engine.

## How it works

- **Real inputs.** Slots, deadlines, material dates, calendars, other bookings and alternative stations come from Manufacturing, Inventory and the working calendars.
- **Bounded search.** A separate process with CPU, memory and time limits solves each change limit. No web request runs the search.
- **Honest status.** *Proven best* appears only after an exhausted search. Otherwise the plan is *best found, not proven*.
- **Second check.** Every plan is validated again outside the search, and once more from the stored Odoo records after applying.
- **All or nothing.** Changed inputs stop the apply. A failure halfway undoes every write. A repeated apply changes nothing.

Read [the architecture](docs/architecture.md) for the data model, the sequence, the locking strategy and what it cannot serialize. [Verification](docs/verification.md) lists the release checks and measured results. [Research](docs/research.md) explains the choice of project.

## Assumptions and limits

- One operation at a time per station. Durations are fixed per station and work does not cross a break.
- At most 32 open work orders in a window of up to 14 days, on a grid of 5 to 60 minutes. Off-grid data is refused.
- A started work order stays fixed. It must be on the grid, which real start times rarely are. A follow-up plan leaves its order out and counts its booking as occupied time.
- Orders with dependencies on other open orders are linked through material dates only.
- Beyond roughly 14 movable operations expect unproven results. For tight limits on large selections the search may find no plan. See the benchmark.
- Odoo already plans around dependencies, alternatives and time off. ShiftRescue does not replace that planner or a commercial scheduling product.

## Repository

| Path | Content |
| --- | --- |
| `addons/shift_rescue/engine` | Scheduling engine in plain Python, no Odoo import |
| `addons/shift_rescue/models` | Snapshot adapter, lifecycle, native apply |
| `addons/shift_rescue/static`, `report` | Owl workspace and printable handover |
| `addons/shift_rescue/tests` | Tests inside Odoo |
| `tests` | Engine tests with an independent exhaustive oracle |
| `tests_browser` | Browser journeys |
| `tools` | Lifecycle, transaction races, benchmark, packaging |

