# Engineering case study

ShiftRescue started as a small scheduler with an Odoo screen. This page describes four problems that changed it. All workloads are synthetic. No factory uses the software.

## 1. The search gave up, and said so

The first release searched with a branch and bound in plain Python. On 32 operations it returned *unknown* for limits of 4, 8 and 12 changes. That was honest, but of no use to a planner.

**What we tried.** CP-SAT, a local search, a large neighbourhood search and a weighted objective, on seeded workloads with equal time. [The algorithm](algorithm.md#alternatives) has the measurements.

**What we chose.** A hybrid. The old search still handles small cases, because it finishes before OR-Tools would have loaded. CP-SAT handles the rest. One proven answer is reused for every other limit it covers.

**What surprised us.** CP-SAT sometimes claimed a proof while a better plan existed. The plans it returned were always valid. The claim was wrong. Two different formulations disagreed, and an evaluation of the exported model without any solver code confirmed it.

The engine now repeats every proof with a second, differently built search. If the two do not agree, the plan is shown as *best found, not proven*. This reduces the risk. It is not a certificate.

[The benchmark](benchmark.md) compares both engines on the same machine with the same time.

## 2. A booking could slip in before the commit

The first release documented a gap. Between the last validation and the commit, another user could book the same station. Neither transaction would see the other.

**First step: make it fail.** Two tests held a transaction open at the exact moment and committed a booking. Both failed on the old code.

**Options.**

| Option | Why not, or why |
| --- | --- |
| Exclusion constraint | Odoo allows overlapping bookings and shows them as conflicts. A constraint would break that |
| `SERIALIZABLE` isolation | It works only if every participant uses it. That is a setting for the whole server |
| Python override of the booking model | Misses other modules and SQL |
| Guard rows with database triggers | Covers every writer, and ordinary bookings do not wait for each other |

**A detail that mattered.** Taking the lock is not enough. If a booking commits while the apply waits, the apply still reads its old view. So it opens a second transaction, captures the inputs again and compares. A difference restarts the request.

**Result.** 20 tests on independent connections pass. Two of them remove a protection and show the double booking return. The trigger adds about 0.06 ms to a booking. [Transactions and concurrency](concurrency.md) states what remains outside.

## 3. Queries grew with the plan

Reading 32 or 248 work orders took 41 queries in both cases. Applying did not scale as well.

| Apply | 32 operations | 248 operations |
| --- | ---: | ---: |
| Queries before | 184 | 409 |
| Queries after | 146 | 154 |
| Milliseconds before | 431 | 1,111 |
| Milliseconds after | 224 | 541 |

The cause was a `browse()` inside a loop. Each call created a record without the shared prefetch of its siblings, so every field was read one record at a time. The machine was shared with other work, so the query counts are the reliable part. `make verify` now fails if the number of queries passes a fixed limit.

## 4. The order that was already late

Every test order had a deadline in the future, on the planning grid. Real orders do not. In a last review before publishing, one order that was due yesterday made the page refuse all of them, and so did a deadline of 10:30:15. An outage is exactly the moment when some orders are already late.

The check protected nothing. The searches only compare a finish with a deadline, so a negative one works. The fix is three lines. The tests are longer: the exhaustive oracle and both searches now agree on overdue orders at every change limit, and native Odoo records cover both cases.

## What we would do next

1. Sit with a production planner. The model assumes fixed durations and no setup time between jobs. Both need checking against a real shop.
2. Add setup times. They are the most common missing rule.
3. Test with a screen reader and the people who use one.
