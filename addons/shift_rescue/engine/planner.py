"""All times are integer minutes from a common start. Intervals are half-open.

Small-instance reference solver. The adapter supplies an already discretized
snapshot. No database, network or wall-clock dependencies.
"""
from collections.abc import Mapping
from dataclasses import dataclass
import heapq
import os

MAX_OPERATIONS = 250  # Accepted by the checker, the baseline and the codec.
EXACT_OPERATIONS = 32  # Accepted by the exact search in this file.
EXACT_STARTS = 1024  # Start slots the exact search lists for one operation.


@dataclass(frozen=True, order=True)
class Slot:
    center: str
    start: int
    end: int


@dataclass(frozen=True)
class Operation:
    key: str
    order: str
    original: Slot
    # The original machine and explicitly allowed alternatives, in minutes.
    durations: tuple[tuple[str, int], ...]
    after: tuple[str, ...] = ()
    release: int = 0
    fixed: bool = False


@dataclass(frozen=True)
class Problem:
    operations: tuple[Operation, ...]
    deadlines: Mapping[str, int]
    windows: tuple[Slot, ...]
    blocked: tuple[Slot, ...] = ()
    step: int = 15


@dataclass(frozen=True)
class Result:
    status: str
    plan: dict[str, Slot] | None
    metrics: tuple[int, int, int, int] | None
    nodes: int


def _conflict(a, b):
    return a.center == b.center and a.start < b.end and b.start < a.end


def _fits(p, slot):
    return any(w.center == slot.center and w.start <= slot.start and slot.end <= w.end
               for w in p.windows) and not any(_conflict(slot, gap) for gap in p.blocked)


def _validate(p):
    if type(p.step) is not int or p.step <= 0:
        raise ValueError("The grid must be a positive integer")
    ops = {op.key: op for op in p.operations}
    if not ops or len(ops) != len(p.operations):
        raise ValueError("Operation keys must be unique and nonempty")
    if len(ops) > MAX_OPERATIONS:
        raise ValueError(f"Use a smaller recovery window, maximum {MAX_OPERATIONS} operations")
    if set(p.deadlines) != {op.order for op in p.operations}:
        raise ValueError("Provide one deadline per production order")
    # A deadline may lie before the window. Such an order is late in every plan.
    if any(type(t) is not int for t in p.deadlines.values()):
        raise ValueError("Invalid deadline")

    def valid(t):
        return type(t) is int and t >= 0 and t % p.step == 0

    for s in p.windows + p.blocked + tuple(op.original for op in p.operations):
        if not s.center or not valid(s.start) or not valid(s.end) or s.end <= s.start:
            raise ValueError("Invalid interval or grid mismatch")
    centers = {w.center for w in p.windows}
    if any(w.center not in centers for w in p.blocked):
        raise ValueError("Unknown blocked work center")
    for op in p.operations:
        lengths = dict(op.durations)
        s = op.original
        if not op.order or not op.key or not valid(op.release) or type(op.fixed) is not bool:
            raise ValueError("Invalid operation")
        if len(lengths) != len(op.durations) or not set(lengths) <= centers:
            raise ValueError("Invalid work center options")
        if lengths.get(s.center) != s.end - s.start or any(
                not valid(v) or v <= 0 for v in lengths.values()):
            raise ValueError("Invalid operation duration")
        if not set(op.after) <= ops.keys():
            raise ValueError("Unknown predecessor")
    # Independent of input order. Fixed and urgent operations go first when ready.
    followers = {key: [] for key in ops}
    missing = {op.key: len(set(op.after)) for op in p.operations}
    for op in p.operations:
        for key in set(op.after):
            followers[key].append(op)

    def rank(op):
        return not op.fixed, p.deadlines[op.order], op.key

    ready = [rank(op) for op in p.operations if not op.after]
    heapq.heapify(ready)
    ordered = []
    while ready:
        op = ops[heapq.heappop(ready)[2]]
        ordered.append(op)
        for follower in followers[op.key]:
            missing[follower.key] -= 1
            if not missing[follower.key]:
                heapq.heappush(ready, rank(follower))
    if len(ordered) < len(ops):
        raise ValueError("Cyclic precedence constraints")
    return ordered


def score(p, plan):
    """Minimize late orders, total tardiness, changed operations, start drift."""
    finish = {}
    moves = drift = 0
    for op in p.operations:
        slot = plan[op.key]
        finish[op.order] = max(finish.get(op.order, 0), slot.end)
        moves += int(slot != op.original)
        drift += abs(slot.start - op.original.start)
    delay = [max(0, finish[k] - due) for k, due in p.deadlines.items()]
    return sum(d > 0 for d in delay), sum(delay), moves, drift


def check_plan(p: Problem, plan: Mapping[str, Slot], cap: int):
    """Reject a proposed plan independently of the search traversal."""
    ops = _validate(p)
    if type(cap) is not int or cap < 0:
        raise ValueError("Invalid change limit")
    if set(plan) != {op.key for op in ops}:
        raise ValueError("Plan must contain every operation exactly once")
    by_center = {}
    for op in ops:
        s = plan[op.key]
        if not isinstance(s, Slot) or type(s.start) is not int or type(s.end) is not int:
            raise ValueError("Invalid proposed slot")
        if s.start % p.step or s.start < op.release:
            raise ValueError("Start before release or off grid")
        if dict(op.durations).get(s.center) != s.end - s.start:
            raise ValueError("Ineligible resource or wrong duration")
        if op.fixed and s != op.original:
            raise ValueError("Fixed operation changed")
        if any(plan[k].end > s.start for k in op.after):
            raise ValueError("Precedence violation")
        if not _fits(p, s):
            raise ValueError("Outside calendar or in blocked time")
        by_center.setdefault(s.center, []).append(s)
    for slots in by_center.values():
        slots.sort()
        if any(a.end > b.start for a, b in zip(slots, slots[1:], strict=False)):
            raise ValueError("Resource double-booked")
    metrics = score(p, plan)
    if metrics[2] > cap:
        raise ValueError("Too many changes")
    return metrics


def _domain(p, op):
    if op.fixed:
        return [op.original] if op.release <= op.original.start and _fits(p, op.original) else []
    slots = set()
    durations = dict(op.durations)
    considered = 0
    for w in p.windows:
        if w.center not in durations:
            continue
        length = durations[w.center]
        for start in range(max(op.release, w.start), w.end - length + 1, p.step):
            considered += 1
            if considered > EXACT_STARTS:
                raise ValueError("Limit the horizon or increase the grid interval")
            s = Slot(w.center, start, start + length)
            if not any(_conflict(s, block) for block in p.blocked):
                slots.add(s)
    return sorted(slots, key=lambda s: (s != op.original, s.end,
                                        abs(s.start - op.original.start), s.center))


def _exact_size(p):
    if len(p.operations) > EXACT_OPERATIONS:
        raise ValueError(f"Use a smaller recovery window, maximum {EXACT_OPERATIONS} operations")


def check_problem(p: Problem, cpsat: bool | None = None):
    """Raise ValueError for inputs no available strategy accepts, without searching.

    ``cpsat`` says whether OR-Tools is available. It works on time ranges, so only
    the exact search limits the number of starts. By default the directory named in
    SHIFT_RESCUE_SOLVER_PATH decides. Nothing is imported from it.
    """
    if cpsat is None:
        from .cpsat import available  # That module imports this one.
        cpsat = available(os.environ.get("SHIFT_RESCUE_SOLVER_PATH") or None)
    ops = _validate(p)
    if not cpsat:
        _exact_size(p)
        for op in ops:
            _domain(p, op)


def solve(p: Problem, cap: int, node_limit: int = 100_000, should_stop=None) -> Result:
    """Depth-first branch and bound. Only a finished search can certify a result.

    ``should_stop`` lets a caller impose a wall-clock limit without giving this
    module a clock. It is polled every 256 nodes.
    """
    if type(cap) is not int or cap < 0 or type(node_limit) is not int or node_limit <= 0:
        raise ValueError("Invalid change or node limit")
    ops = _validate(p)
    _exact_size(p)
    return _search(p, ops, [_domain(p, op) for op in ops], cap, node_limit, should_stop)


def _search(p, ops, domains, cap, node_limit, should_stop=None):
    """Exhaust the given start domains. Restricted domains prove nothing globally."""
    if not all(domains):
        return Result("infeasible", None, None, 0)
    minimum = [0] * (len(ops) + 1)
    for i in reversed(range(len(ops))):
        minimum[i] = minimum[i + 1] + int(ops[i].original not in domains[i])
    trial = {}
    best = answer = None
    nodes = 0
    stopped = False

    def visit(i, changes, drift):
        nonlocal best, answer, nodes, stopped
        if changes + minimum[i] > cap:
            return
        if nodes >= node_limit or (should_stop and nodes % 256 == 0 and should_stop()):
            stopped = True
            return
        nodes += 1
        # Completion times of assigned operations lower-bound their order's finish.
        end = {}
        for j in range(i):
            task = ops[j]
            end[task.order] = max(end.get(task.order, 0), trial[task.key].end)
        delays = [max(0, v - p.deadlines[k]) for k, v in end.items()]
        bound = (sum(d > 0 for d in delays), sum(delays), changes + minimum[i], drift)
        if best is not None and bound >= best:
            return
        if i == len(ops):
            best = bound
            answer = trial.copy()
            return
        op = ops[i]
        earliest = max((trial[k].end for k in op.after), default=0)
        for s in domains[i]:
            change_count = changes + int(s != op.original)
            if change_count + minimum[i + 1] > cap:
                continue
            if s.start < earliest or any(_conflict(s, other) for other in trial.values()):
                continue
            trial[op.key] = s
            visit(i + 1, change_count, drift + abs(s.start - op.original.start))
            del trial[op.key]
            if stopped:
                return

    visit(0, 0, 0)
    if answer is None:
        return Result("unknown" if stopped else "infeasible", None, None, nodes)
    if check_plan(p, answer, cap) != best:
        raise RuntimeError("The returned schedule failed independent validation")
    return Result("feasible" if stopped else "optimal", answer, best, nodes)
