"""Bounded strategy for snapshots the exact search cannot exhaust.

Start from a feasible plan and repeatedly re-optimize a small neighbourhood
exactly while every other operation keeps its incumbent slot. The result is a
validated feasible plan. It is never reported as a proven optimum.
"""
from dataclasses import replace

from .baseline import delay_in_place
from .planner import Result, _domain, _search, _validate, check_plan, solve

NEIGHBOURHOOD = 5
LOCAL_NODES = 1_500  # Many small searches beat a few long ones. See the benchmark.
EXACT_SIZE = 14  # Above this many movable operations a full proof is unlikely.


def _neighbourhood(p, ops, plan, seed):
    """The seed, its direct dependencies, then the nearest station competitors."""
    chosen = [seed.key]
    linked = [op.key for op in ops if op.key in seed.after or seed.key in op.after]
    centers = {center for center, _ in seed.durations}
    rivals = sorted((op for op in ops if centers & {c for c, _ in op.durations}),
                    key=lambda op: (abs(plan[op.key].start - plan[seed.key].start), op.key))
    for key in linked + [op.key for op in rivals]:
        if key not in chosen:
            chosen.append(key)
    return set(chosen[:NEIGHBOURHOOD])


def improve(p, cap, plan, node_limit, should_stop=None, enough=lambda metrics: False):
    """Improve a valid plan until no neighbourhood helps, a limit or ``enough``."""
    ops = _validate(p)
    metrics = check_plan(p, plan, cap)
    full = {op.key: _domain(p, op) for op in ops}
    nodes = 0
    better = True
    while better:
        better = False
        finish = {}
        for op in ops:
            finish[op.order] = max(finish.get(op.order, 0), plan[op.key].end)
        seeds = sorted((op for op in ops if not op.fixed), key=lambda op: (
            finish[op.order] <= p.deadlines[op.order], plan[op.key].start, op.key))
        for seed in seeds:
            if enough(metrics) or nodes >= node_limit or (should_stop and should_stop()):
                return Result("feasible", plan, metrics, nodes)
            free = _neighbourhood(p, ops, plan, seed)
            domains = [full[op.key] if op.key in free else [plan[op.key]] for op in ops]
            local = _search(p, ops, domains, cap, min(LOCAL_NODES, node_limit - nodes), should_stop)
            nodes += local.nodes
            if local.metrics is not None and local.metrics < metrics:
                plan, metrics, better = local.plan, local.metrics, True
    return Result("feasible", plan, metrics, nodes)


def _within_limit(p, cap, plan, node_limit, should_stop):
    """Reduce the changes of a plan that exceeds the limit.

    With deadlines out of reach the shared objective ranks plans by changes
    alone, so the same local search looks for one inside the limit.
    """
    relaxed = replace(p, deadlines={
        key: max(w.end for w in p.windows) for key in p.deadlines})
    return improve(relaxed, len(p.operations), plan, node_limit, should_stop,
                   lambda metrics: metrics[2] <= cap)


def recover(p, cap, node_limit=100_000, should_stop=None, seeds=()):
    """Exact search first. On a limit, improve the best plan already in hand.

    ``seeds`` are plans found for smaller change limits, so a larger limit can
    never report a worse outcome than a smaller one.
    """
    movable = sum(not op.fixed for op in p.operations)
    exact_budget = max(1, node_limit // (2 if movable <= EXACT_SIZE else 6))
    exact = solve(p, cap, exact_budget, should_stop)
    if exact.status in ("optimal", "infeasible"):
        return exact
    budget, used = max(1, node_limit - exact.nodes), 0
    delayed = delay_in_place(p)
    if delayed is not None and exact.plan is None and not seeds:
        reduced = _within_limit(p, cap, delayed, max(1, budget // 2), should_stop)
        delayed, used = reduced.plan, reduced.nodes
    ranked = []
    for plan in (exact.plan, delayed, *seeds):
        if plan is not None:
            try:
                ranked.append((check_plan(p, plan, cap), sorted(plan.items()), plan))
            except ValueError:
                continue  # Over this change limit.
    if not ranked:
        return replace(exact, nodes=exact.nodes + used)
    best = min(ranked, key=lambda row: row[:2])[2]
    local = improve(p, cap, best, max(1, budget - used), should_stop)
    return Result("feasible", local.plan, local.metrics, exact.nodes + used + local.nodes)
