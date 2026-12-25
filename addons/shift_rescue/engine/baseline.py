"""Delay in place, a transparent comparison policy. It is not Odoo's planner.

Every operation keeps its work center. Operations are taken by original start
time and each gets the earliest free slot that is not before its original one.
The policy has no change limit and does not look ahead.
"""
from .planner import Slot, _conflict, _fits, _validate


def _earliest(center, start, length, windows, busy):
    """First start whose slot lies in one window and avoids every busy interval."""
    for w in windows:
        at = max(start, w.start)
        while at + length <= w.end:
            slot = Slot(center, at, at + length)
            ends = [gap.end for gap in busy if _conflict(slot, gap)]
            if not ends:
                return slot
            at = max(ends)  # All interval ends lie on the grid.
    return None


def delay_in_place(p):
    """Return a complete plan, or None when an operation has no remaining slot."""
    ops = {op.key: op for op in _validate(p)}
    plan = {key: op.original for key, op in ops.items() if op.fixed}
    if any(op.release > op.original.start or not _fits(p, op.original)
           for op in ops.values() if op.fixed):
        return None
    windows, busy = {}, {w.center: [] for w in p.windows}
    for w in sorted(p.windows, key=lambda w: (w.start, w.end)):
        windows.setdefault(w.center, []).append(w)
    for gap in (*p.blocked, *plan.values()):
        busy[gap.center].append(gap)
    waiting = {key for key, op in ops.items() if not op.fixed}
    while waiting:
        ready = [ops[key] for key in waiting if all(k in plan for k in ops[key].after)]
        op = min(ready, key=lambda x: (x.original.start, x.original.end, x.key))
        center, length = op.original.center, op.original.end - op.original.start
        slot = _earliest(
            center, max([op.original.start, op.release, *(plan[k].end for k in op.after)]),
            length, windows[center], busy[center])
        if slot is None:
            return None
        plan[op.key] = slot
        busy[center].append(slot)
        waiting.remove(op.key)
    # Fixed successors may start before a delayed predecessor ends.
    if any(plan[k].end > plan[key].start for key, op in ops.items() for k in op.after):
        return None
    return plan
