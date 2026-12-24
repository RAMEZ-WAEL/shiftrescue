# Architecture

ShiftRescue adds a review step between a disruption and the native schedule. Odoo keeps ownership of orders, work orders, bookings and stock. The addon owns the snapshots, the comparison, the decision and the audit trail.

## Data model

```mermaid
erDiagram
    SCENARIO ||--|{ LINE : selects
    SCENARIO ||--o{ RUN : "is compared in"
    SCENARIO ||--o{ EVENT : "is audited by"
    RUN ||--|{ CANDIDATE : offers
    SCENARIO }o--o| CANDIDATE : proposes
    SCENARIO }o--o| SCENARIO : revises
    LINE }o--|| MRP_WORKORDER : "points to"
    GUARD ||--|| MRP_WORKCENTER : serializes
    MRP_PRODUCTION ||--|{ MRP_WORKORDER : contains
    MRP_WORKORDER ||--|| CALENDAR_BOOKING : occupies
```

| Model | Role | Who changes it |
| --- | --- | --- |
| `shift.rescue.scenario` | Inputs, state, decision | Planner edits inputs. Every other field changes through an action |
| `shift.rescue.line` | Selected work orders and locks | Planner, before a proposal |
| `shift.rescue.run` | Immutable snapshot, limits, input version | Created by a comparison |
| `shift.rescue.candidate` | Immutable result for one change limit | Created by a finished run |
| `shift.rescue.event` | Append-only audit entry | Written by each transition |
| `shift.rescue.guard` | One counter per work center | Updated by each apply |

## From records to a decision

```mermaid
sequenceDiagram
    actor P as Planner
    actor S as Supervisor
    participant O as ShiftRescue in Odoo
    participant W as Solver process
    participant N as Native records
    P->>O: Compare schedules
    O->>N: Read with the planner's rights
    O->>O: Store snapshot and input version
    Note over O,W: A scheduled job starts the search, not the web request
    O->>W: Problem, node, time and memory limits
    W-->>O: One result per change limit
    O->>O: Check each plan again, then publish
    P->>O: Propose one plan with a reason
    S->>O: Approve the plan on screen
    O->>N: Read again, compare input version
    S->>O: Apply
    O->>N: Lock, read again, compare
    alt Inputs changed
        O-->>S: Out of date, with the reasons
    else Unchanged
        O->>N: Write inside a savepoint
        O->>N: Re-read and verify
        O-->>S: Applied, or everything undone
    end
```

## Native sources

| Input | Odoo source |
| --- | --- |
| Original slot | `mrp.workorder` dates, checked against its calendar booking |
| Deadline | `mrp.production.date_deadline`, never a planned finish |
| Material release | Reserved moves are ready. Others use the forecast date of their confirmed supply. No dated supply is an error |
| Eligible stations | Planned center plus native alternatives, narrowed by the operation's **Recovery stations** setting |
| Duration on another station | Odoo's own calculation, offered only when the value Odoo will store is identical and on the grid |
| Working time | Calendar attendances in the calendar's time zone, converted to UTC |
| Occupied time | Other bookings and time off. The scenario's own bookings are left out by record id |

Working time is rounded inwards and foreign bookings outwards. A work order that is off the grid, crosses a break, is unplanned or lies outside the window is refused with a message.

Occupied time is the only elevated read. A shared station may hold bookings of a company the planner cannot see. The snapshot keeps the interval and drops the name.

## Search

The objective is ordered: late orders, late minutes, changed operations, total start shift. A changed station or time counts as one change.

1. `solve` is an exhaustive branch and bound. Only this step can report *Proven best in this window* or *Proven impossible*.
2. If it reaches its node or time limit, `recover` takes the best valid plan in hand and re-optimizes groups of five operations. The result is reported as *Best found, not proven*.
3. Without any valid plan the answer is *No answer within the limit*.

Each run uses one child process with CPU, memory and wall-time limits. The parent recomputes the metrics with `check_plan` and refuses a mismatch. **Delay in place** is a comparison policy: every operation keeps its station and takes the earliest free slot in original start order. It is not Odoo's planner.

## Transactions

Odoo runs at PostgreSQL `REPEATABLE READ`. An apply does the following in one transaction:

1. Lock the scenario row.
2. Update the guard row of each station in id order, then lock orders, work orders and bookings in id order.
3. Capture the inputs again and compare the input version.
4. Write through `mrp.workorder.write` inside a savepoint. Add the outage as native time off unless time off already covers it.
5. Flush, clear the cache, re-read and verify dates, stations, bookings, order spans, quantities, reservations, stock and other bookings. Capture the stored schedule as a new problem and check it with zero changes.

A second apply that started on older data fails on the updated guard row and Odoo restarts it on fresh data. A lock without an update would leave no trace for that check. `tools/transactions.py` contains the counterexample: with the guard disabled, two plans double-book the same binder.

**Not serialized:** a native booking created or moved by another session for a work order outside the scenario, after step 3 and before commit. Odoo itself accepts overlapping bookings and flags them in its planning view. The next comparison sees them.

## Authority

| Role | Can do |
| --- | --- |
| Viewer | Read scenarios of active companies. Receives no Manufacturing access |
| Planner | Edit inputs, compare, propose, revise |
| Supervisor | Approve, reject and apply plans that someone else proposed |
| Manufacturing user | No ShiftRescue access |

Lifecycle fields are refused on direct create and write. Internal writes carry a Python object in the context, which no remote caller can send. Approval requires the digest of the plan shown on screen. The digest covers the input version and every slot.

A plan that went stale or failed is final. A correction starts as a new scenario on current records. There is no automatic reversal, because later work may depend on the applied times.
