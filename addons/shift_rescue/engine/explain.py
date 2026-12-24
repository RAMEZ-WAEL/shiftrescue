"""Name the constraint behind each slot. Returns codes. The caller words them."""
from .planner import _conflict


def explain(p, plan, outage=()):
    """Map each operation to why it moved and what holds its new start.

    ``cause`` states what makes the original slot unusable in this plan.
    ``holds`` lists the constraints that touch the planned start exactly.
    """
    reasons = {}
    for op in p.operations:
        slot, original = plan[op.key], op.original
        others = [(key, s) for key, s in sorted(plan.items()) if key != op.key]
        cause = {"code": "fixed" if op.fixed else "kept"}
        if slot != original:
            if any(_conflict(original, gap) for gap in outage):
                cause = {"code": "outage"}
            elif op.release > original.start:
                cause = {"code": "release"}
            else:
                late = [k for k in op.after if plan[k].end > original.start]
                taken = [k for k, s in others if _conflict(s, original)]
                blocked = any(_conflict(original, gap) for gap in p.blocked)
                if late:
                    cause = {"code": "predecessor", "by": max(late, key=lambda k: plan[k].end)}
                elif taken:
                    cause = {"code": "station", "by": taken[0]}
                else:
                    cause = {"code": "blocked" if blocked else "choice"}
        holds = []
        if op.fixed:
            holds.append({"code": "fixed"})
        if op.release and op.release == slot.start:
            holds.append({"code": "release"})
        holds += [{"code": "predecessor", "by": k} for k in op.after if plan[k].end == slot.start]
        holds += [{"code": "station", "by": k} for k, s in others
                  if s.center == slot.center and s.end == slot.start and k not in op.after]
        if any(gap.center == slot.center and gap.end == slot.start for gap in p.blocked):
            holds.append({"code": "blocked"})
        if any(w.center == slot.center and w.start == slot.start for w in p.windows):
            holds.append({"code": "shift"})
        reasons[op.key] = {"cause": cause, "holds": holds}
    return reasons
