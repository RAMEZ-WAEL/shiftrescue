# Transactions and concurrency

ShiftRescue writes to a schedule that other people and jobs change at the same time. This page explains how an apply stays correct, what is proven by tests, and where the protection ends.

## The problem

Odoo runs every request at PostgreSQL `REPEATABLE READ`. The transaction sees the database as it was at its first query. Two effects follow:

- A plan can be validated against data that somebody else has already replaced.
- Row locks do not help on their own. A transaction that waits for a lock still reads its old view afterwards.

Odoo also allows two bookings to overlap on one station. It marks the conflict in its planning view and leaves the decision to a person. A database constraint against overlaps would therefore reject schedules that Odoo accepts, so this addon does not add one.

Release 19.0.2.0.0 had a gap. A booking for other work could commit between the last validation and the commit of an apply. Two tests reproduced it before the fix.

## The protocol

Every station has one row in `shift_rescue_guard`.

| Who | What it does with the row | Effect |
| --- | --- | --- |
| Apply | Updates it, for all stations of the plan, in id order | Excludes everybody else until commit |
| Any write of station time | Takes `FOR SHARE`, in a database trigger | Waits only for an open apply |

The triggers sit on `resource_calendar_leaves`, `resource_calendar_attendance`, `resource_calendar` and `resource_resource`. Every booking and time off in Odoo is a row in the first table. A trigger also covers other modules and plain SQL, which an override in Python would miss.

```mermaid
sequenceDiagram
    participant A as Apply
    participant G as Guard rows
    participant B as Ordinary booking
    B->>G: Shared lock (trigger)
    A->>G: Update, waits up to 4 s
    B->>B: Commit
    G-->>A: Exclusive
    A->>A: Compare own view with a new transaction
    Note over A: The booking shows up here. Restart, then "out of date"
```

```mermaid
sequenceDiagram
    participant A as Apply
    participant G as Guard rows
    participant B as Ordinary booking
    A->>G: Update
    A->>A: Validate, write, re-read
    B->>G: Shared lock (trigger), waits
    A->>A: Commit
    G-->>B: Row changed since your view, serialization error
    Note over B: Odoo restarts the request, which now sees the new schedule
```

The steps of an apply, all in one transaction:

1. Lock the scenario row.
2. Update the guard rows. Then lock orders, work orders and their bookings.
3. Take a snapshot of the inputs in this transaction and another in a new one. If they differ, raise a concurrency error. Odoo restarts the request with a current view.
4. Compare the snapshot with the approved input version. Any difference ends as *Out of date*, with the reasons.
5. Write inside a savepoint, read everything back, verify. A failure undoes every write.
6. Commit, which releases the guards.

Shared locks do not block each other, so ordinary bookings never wait for ordinary bookings. In the test environment the trigger adds about 0.06 ms to a booking.

## Tests

`tools/transactions.py` runs on independent database connections with real commits. A thread is held at the exact point of interest.

| Situation | Expected and observed |
| --- | --- |
| Two supervisors approve | One approval is stored |
| Second apply of the same plan, at once or later | Refused while busy, then the first result again without writes |
| Two plans for the same work | One is applied, the other is out of date |
| Two plans for different work on one station | One is applied, the other is out of date |
| Two applies at the same moment | No deadlock, one is applied |
| Booking open when the apply starts, commits while it waits | Out of date, no overlap |
| Booking after validation, before the apply commits | Waits, restarts once, sees the new schedule |
| The same booking through plain SQL | Out of date, no overlap |
| Booking transaction that stays open | The apply gives up after 4 s and asks to retry. State stays *Approved* |
| Time off, shorter shift, slower station, holiday for everyone | Out of date |
| Calendar change while an apply is open | Waits, then restarts |
| Apply rolls back while a booking waits | The booking continues without a restart |
| Two ordinary bookings on one station | Neither waits |
| Search process or server dies | The run is closed as failed, the planner can compare again |

Two counterexamples keep the tests honest. Without the guard, two plans double-book a station. Without the triggers, a late booking overlaps the applied plan.

## Where it ends

The protocol guarantees this: when an apply commits, no booking, time off or working-hours change that it did not see has been committed for its stations. It does not cover the following.

- **After the commit.** Odoo lets a person overbook the station a second later. The recovery page checks an applied plan against live bookings each time it opens, lists conflicts and offers a revision.
- **Material dates, deadlines and station speed** have no trigger. A change that commits while an apply is open is equal to the same change one moment after it. No station is double-booked by it. The next comparison sees it.
- **Clients outside Odoo at `READ COMMITTED`** wait for an open apply but are not restarted. They may then insert an overlap, which is reported as described above.
- **A person with database rights** can disable triggers.
- **Requests without Odoo's retry loop**, such as a custom script with its own cursor, receive the serialization error and must repeat their work.

## Operation

- The triggers are created when the addon is installed or updated, and removed when it is uninstalled. `make test` checks that planning works after an uninstall.
- A database restored without triggers gets them back with an update of the addon.
- `SELECT tgname, tgrelid::regclass FROM pg_trigger WHERE tgname LIKE 'shift_rescue%';` must return eight rows.
