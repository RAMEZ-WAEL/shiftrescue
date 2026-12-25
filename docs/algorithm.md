# Search

This page describes how ShiftRescue finds a recovery plan and what its answers mean. The code is in `addons/shift_rescue/engine/`. It does not import Odoo. Measurements are in [benchmark.md](benchmark.md).

## Problem

Times are whole minutes from a common start and lie on a grid, 15 minutes by default. Intervals are half-open, so one job may start when another ends.

- Each operation has a list of eligible stations. The duration may differ per station.
- A station works in windows. Breaks, stops and other bookings are removed from them.
- An operation runs without a pause inside one window and occupies one station.
- An operation starts after its predecessors end and not before its release time.
- A fixed operation keeps its slot.
- An operation is *changed* when its station or its time differs from the original. The change limit is a hard rule.

## Objective

Plans are compared in this order. A later goal only breaks ties in the earlier ones.

1. Number of late orders
2. Total late minutes
3. Number of changed operations
4. Total shift of start times

`planner.check_plan` checks every rule and computes these numbers. It shares no code with the CP-SAT model. Every plan passes it in the search process. Odoo runs it again before publishing.

## Strategy

`strategy.compare` answers a list of change limits in one process.

1. **Exact search.** `planner.solve` gets 10,000 nodes per limit, about 0.1 s. It starts at the smallest limit and stops at the first one it cannot finish. The six-operation reference case ends here, and OR-Tools is never loaded.
2. **Counting.** If some jobs need more time than all their stations have left, no plan exists. This check uses no solver.
3. **Fewest changes.** CP-SAT finds the smallest number of changes any plan needs. All smaller limits are impossible. The plan it finds is valid for every other limit.
4. **Largest limit.** Its answer is a floor for all smaller limits, because a smaller limit only removes plans. If the best plan uses few changes, it is also the answer for the limits in between.
5. **Remaining limits**, smallest first and then midpoints. Each search starts from the best plan known for its limit.
6. **Second pass.** Unused budget goes to limits without a proof.

A larger limit never reports a worse plan than a smaller one, because all plans are shared.

`engine` in a result says `exact`, `cpsat` or `local`. A result of step 2 is labelled `cpsat`, because it belongs to that part of the strategy.

Without OR-Tools the engine uses the search of version 19.0.2.0.0 (`improve.recover`) for up to 32 operations. For larger selections it can only report the delay-in-place plan, if that respects the limit, or no answer. `check_problem` refuses those selections beforehand.

## CP-SAT model

Time is counted in grid steps.

| Element | Model |
| --- | --- |
| Start | One integer variable per operation |
| Station choice | One Boolean and one start variable per eligible station, exactly one chosen |
| Windows, breaks, stops, release | Removed from the domain of each start variable |
| One job at a time | `NoOverlap` per station over optional intervals |
| Precedence | Linear inequality between end and start |
| Unchanged operation | A Boolean that implies the original start and station |
| Change limit | Sum of changed operations is at most the limit |
| Late order | A Boolean and the number of steps past the deadline |

The four goals are minimized one after the other. Each stage keeps the values reached before it. There are no combined weights, so there is no weight to choose and no risk of overflow. The largest coefficient is the grid step.

## Status

| Status | Meaning |
| --- | --- |
| `optimal` | No better plan exists in this window. Either the exact search finished, or two different CP-SAT searches agreed, or every goal reached a limit already proven for a larger change limit |
| `infeasible` | No plan respects the limit. Same kinds of evidence, or counting |
| `feasible` | A valid plan without a complete proof |
| `unknown` | The budget ended without a plan. One may exist |

`bounds` holds late orders and late minutes that no plan can beat, compared in that order. For `feasible` rows it comes from one search only, so it is weaker evidence than a status of `optimal`.

## False proofs in OR-Tools

During development CP-SAT 9.15.6755 sometimes reported `OPTIMAL` or `INFEASIBLE` when a better plan existed. The returned plans were always valid. Only the claim was wrong.

We confirmed this without solver code. A small script read the exported model file and evaluated two assignments against every constraint. Both were valid, and one was better than the reported optimum. The public issue tracker of OR-Tools holds similar reports for this version, for example [5552](https://github.com/google/or-tools/issues/5552), [5761](https://github.com/google/or-tools/issues/5761) and [5780](https://github.com/google/or-tools/issues/5780). The cause named in 5780 lies in a linear relaxation for two-dimensional packing, which our models do not contain. We have not found the cause of our cases.

We compared four variants on 4,734 pairs of a random instance and a change limit, with 12 to 45 operations. A result counts as false when another variant found a better valid plan.

| Variant | False results |
| --- | ---: |
| One start variable shared by all stations, default settings | 5 |
| One start variable per station, default settings | 1 |
| One start variable per station, reduced settings | 0 |
| Pairwise ordering instead of `NoOverlap`, reduced settings | 0 |

Reduced settings switch off presolve, probing, linear relaxation, clause inprocessing and the dual scheduling heuristics. With the shared start variable, reduced settings also failed once in another run. No single setting removed the problem everywhere.

The engine therefore does three things.

1. It uses the variant in the third row to search.
2. It repeats every proof with a second search. Up to 4,000 pairs of operations that may meet, this uses the model in the fourth row, which contains no `NoOverlap`. Our 250-operation case has 10,851 pairs. There the second search uses the first model with another seed and other propagation rules. That check is less independent.
3. If the second search finds a better plan, the engine continues from it. If the second search does not finish, the status is `feasible`.

We then ran the shipped code on 3,417 new pairs with 10 to 55 operations and compared it with three separate searches. No false result was seen in any of them, and the second search never had to correct the first. The second search did cost proofs: 68 answers stayed `feasible` or `unknown` within the test budget, against 8 for the first search alone. The comparison favours the first search, which had this budget for each of its four stages.

This lowers the risk. It does not remove it. An `optimal` from CP-SAT is strong evidence and not a certificate. An `optimal` from the exact search does not depend on OR-Tools.

## Repeatability

The same input gives the same answer with the same versions.

- One thread and fixed seeds
- Input is sorted before modelling, so the order of records has no effect
- The budget is CP-SAT's deterministic time, 0.2 units per allowed second. Above 100 operations the rate drops, because each unit takes longer there

Wall time is a safety net. If it ends a search, all rows that may depend on it have `reproducible: false`. A slow or busy machine can cause that. Loading OR-Tools counts against the wall time too.

The budget does not depend on the number of limits, and it ignores the fixed cost of each search. With 13 limits and 100 or more operations, the clock therefore ends the search even on an idle machine. [benchmark.md](benchmark.md) has the numbers.

One thread was chosen over `interleave_search` by measurement, see below. It also keeps the CPU limit of the process simple.

## Complexity

**The problem is NP-hard.** Take one station and stops that cut its time into bins of equal size. Jobs of given lengths fit only if they can be packed into the bins. This is 3-PARTITION, which is strongly NP-complete. So even finding any plan is hard, before any goal is considered.

**Exact search.** With n operations, d possible slots each and a limit of k changes, the tree has up to the sum over j ≤ k of C(n, j) · dʲ leaves. For 32 operations, 50 slots and 4 changes that is about 2 · 10¹¹. The bounds cut most of it, but not the growth. About 14 movable operations is the practical limit for a proof.

**Model size.** Let m be the number of operation and station pairs. The first model has O(n + m) variables and constraints. The second has up to O(n²) ordering choices.

| Operations | Variables | Constraints | Pairs in the second model |
| ---: | ---: | ---: | ---: |
| 12 | 70 | 101 | 30 |
| 20 | 118 | 169 | 90 |
| 32 | 190 | 271 | 240 |
| 50 | 306 | 421 | 383 |
| 100 | 729 | 991 | 1,671 |
| 250 | 2,950 | 3,636 | 10,851 |

**Effort per stage.** Deterministic units for 32 operations and 10 changes:

| Search | Late orders | Late minutes | Changes | Start shift |
| --- | ---: | ---: | ---: | ---: |
| First | 0.003 | 0.216 | 0.053 | 0.360 |
| Second | 0.010 | 0.482 | 0.175 | 0.616 |

The number of late orders is easy to settle here. Late minutes and start shift take most of the time. The second search costs about twice the first.

## Alternatives

Measured on a shared development machine. Times vary, so small differences mean little.

| Alternative | Evidence | Decision |
| --- | --- | --- |
| CP-SAT with default settings | 100 operations, 24 changes: 14.3 s against 7.2 s with reduced settings, same answer. The variant in row two above needed 539 s against 173 s on 1,713 pairs | Reduced settings |
| `interleave_search` on one thread | 100 operations, 24 changes, default settings: 15.4 s against 11.0 s. 250 operations, 30 changes, 6 s: 2 late orders and 2,790 minutes, against 2 and 2,730 for the search we use | Not used |
| One weighted objective | 250 operations, 30 changes, 6 s: 3 late orders and 1,560 minutes, against 2 and 2,730 when late orders come first. The second plan ranks higher | Separate stages |
| Fixing distant work and improving small groups with CP-SAT | 8 instances with 100 and 250 operations, 8 s against 3 to 7 s for the staged search: worse in 5, better in 3 | Not used |
| Starting from known plans | Every stage starts from the best plan of any limit | Used |
| Local search without CP-SAT | No plan for 32 operations at limits 4, 8 and 12 | Fallback only |
| Better bounds or symmetry rules for the exact search | Not measured. CP-SAT already proves cases with 32 to 50 operations. The exact search is most useful as a simple reference | Not changed |
| Charging loading and fixed costs to the budget, and starting from a middle limit above 100 operations | 100 and 150 operations, 3 or 13 limits, equal CPU time: 18 of 93 limits better, 40 worse, 35 the same. The comparison was stopped early and does not cover 250 operations | Not used |
| Another constraint solver | Not measured. It would add a second dependency. The scheduling constraints needed here are the same | Not used |

## Limits

- At most 250 operations. Above about 50, expect plans without a full proof.
- Above 50 operations Odoo compares 5 limits instead of 13. With 250 operations the default 20 s is still too short for a repeatable result, 60 s is enough. More time can even give a worse plan for some limits.
- When almost all station time is needed, the search may find no plan and no proof. The benchmark contains such a case with 32 operations.
- One job per station at a time, fixed durations, no setup times, no pauses inside a job, no operator capacity.
- The window is a boundary. A better plan may need work outside the selection.
- The solver version is pinned. After an upgrade, run the tests again. They include instances that provoked false proofs.
