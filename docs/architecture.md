# Architecture

ShiftRescue adds a review step between a disruption and the native schedule. Odoo keeps ownership of orders, work orders, bookings and stock. The addon owns the snapshots, the comparison, the decision and the audit trail.

## Data model

```mermaid
erDiagram
    SCENARIO ||--|{ LINE : selects
    SCENARIO ||--o{ PERIOD : "adds stops and assumptions"
    SCENARIO ||--o{ RUN : "is compared in"
    SCENARIO ||--o{ EVENT : "is audited by"
    RUN ||--|{ CANDIDATE : offers
    SCENARIO }o--o| CANDIDATE : proposes
    SCENARIO }o--o| SCENARIO : revises
    LINE }o--|| MRP_WORKORDER : "points to"
    PERIOD }o--|| MRP_WORKCENTER : concerns
    SCENARIO }o--o| MRP_WORKCENTER : "main stop"
    GUARD ||--|| MRP_WORKCENTER : serializes
    MRP_PRODUCTION ||--|{ MRP_WORKORDER : contains
    MRP_WORKORDER ||--o| CALENDAR_LEAVE : "is booked as"
    MRP_WORKCENTER ||--|| RESOURCE : is
    RESOURCE ||--o{ CALENDAR_LEAVE : "is occupied by"
    SCENARIO {
        char name
        selection state
        datetime outage_start
        datetime horizon_start
        integer max_changes
        json result
    }
    PERIOD {
        selection kind "stop or extra"
        datetime date_start
        datetime date_end
    }
    RUN {
        json snapshot
        char fingerprint
        json limits
        boolean what_if
        selection status
    }
    CANDIDATE {
        integer change_limit
        selection status
        selection engine
        integer bound_late_orders
        json plan
        char digest
    }
    GUARD {
        integer revision
    }
```

| Model | Role | Who changes it |
| --- | --- | --- |
| `shift.rescue.scenario` | Inputs, state, decision | Planner edits inputs. Every other field changes through an action |
| `shift.rescue.line` | Selected work orders and locks | Planner, before a proposal |
| `shift.rescue.period` | Other stations that stop, extra working time to try out | Planner, before a proposal |
| `shift.rescue.run` | Immutable snapshot, limits, input version | Created by a comparison |
| `shift.rescue.candidate` | Immutable result for one change limit | Created by a finished run |
| `shift.rescue.event` | Append-only audit entry | Written by each transition |
| `shift.rescue.guard` | One counter per work center | Updated by each apply, locked by each booking |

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
| Deadline | `mrp.production.date_deadline`, never a planned finish. It may lie in the past. Seconds are dropped, so a late order is never shown as on time |
| Material release | Reserved moves are ready. Others use the forecast date of their confirmed supply. No dated supply is an error |
| Eligible stations | Planned center plus native alternatives, narrowed by the operation's **Recovery stations** setting |
| Duration on another station | Odoo's own calculation, offered only when the value Odoo will store is identical and on the grid |
| Working time | Calendar attendances in the calendar's time zone, converted to UTC |
| Occupied time | Other bookings and time off. The scenario's own bookings are left out by record id |

Working time is rounded inwards and foreign bookings outwards. A work order that is off the grid, crosses a break, is unplanned or lies outside the window is refused with a message.

Occupied time is the only elevated read. A shared station may hold bookings of a company the planner cannot see. The snapshot keeps the interval and drops the name.

Work that has started runs at real times, which are rarely on the grid. It is kept as occupied time until its expected end, and the next operation of its order cannot start before that.

## Search

One child process with CPU, memory and wall-time limits solves all change limits of a run. Small cases are exhausted by a branch and bound in plain Python. Larger ones go to the CP-SAT solver of OR-Tools. The parent recomputes the metrics of every plan with `check_plan` and refuses a mismatch. [The algorithm](algorithm.md) describes the model, the objective, the proofs and the complexity.

The process reports better plans while it still searches. If it has to be stopped, the plans found so far are kept and shown as not proven.

OR-Tools is installed outside Odoo's Python path. Only the search process imports it. Without it the addon still works for up to 32 operations.

A comparison with extra working time is a **what-if**. The server refuses to propose it, because the time is not in the calendar.

## Transactions

An apply updates one guard row per station. Database triggers make every booking, time off and calendar change take a shared lock on the same row. The apply then compares its view with a new transaction before it writes. [Transactions and concurrency](concurrency.md) has the protocol, the tests and the limits.

After the apply, the page compares the stored result with live bookings and reports later conflicts.

## Authority

| Role | Can do |
| --- | --- |
| Viewer | Read scenarios of active companies. Receives no Manufacturing access |
| Planner | Edit inputs, compare, propose, revise |
| Supervisor | Approve, reject and apply plans that someone else proposed |
| Manufacturing user | No ShiftRescue access |

Lifecycle fields are refused on direct create and write. Internal writes carry a Python object in the context, which no remote caller can send. Approval requires the digest of the plan shown on screen. The digest covers the input version and every slot.

A plan that went stale or failed is final. A correction starts as a new scenario on current records. There is no automatic reversal, because later work may depend on the applied times.
