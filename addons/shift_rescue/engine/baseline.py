"""Delay in place, a transparent comparison policy. It is not Odoo's planner.

Every operation keeps its work center. Operations are taken by original start
time and each gets the earliest free slot that is not before its original one.
The policy has no change limit and does not look ahead.
"""
from .planner import Slot, _conflict, _fits, _validate


def delay_in_place(p):
    """Return a complete plan, or None when an operation has no remaining slot."""
    ops = {op.key: op for op in _validate(p)}
    plan = {key: op.original for key, op in ops.items() if op.fixed}
    if any(op.release > op.original.start or not _fits(p, op.original)
           for op in ops.values() if op.fixed):
        return None
    waiting = {key for key, op in ops.items() if not op.fixed}
    while waiting:
        ready = [ops[key] for key in waiting if all(k in plan for k in ops[key].after)]
        op = min(ready, key=lambda x: (x.original.start, x.original.end, x.key))
        center, length = op.original.center, op.original.end - op.original.start
        start = max([op.original.start, op.release, *(plan[k].end for k in op.after)])
        last = max((w.end for w in p.windows if w.center == center), default=0)
        while start + length <= last:
            slot = Slot(center, start, start + length)
            if _fits(p, slot) and not any(_conflict(slot, other) for other in plan.values()):
                break
            start += p.step
        else:
            return None
        plan[op.key] = slot
        waiting.remove(op.key)
    # Fixed successors may start before a delayed predecessor ends.
    if any(plan[k].end > plan[key].start for key, op in ops.items() for k in op.after):
        return None
    return plan
