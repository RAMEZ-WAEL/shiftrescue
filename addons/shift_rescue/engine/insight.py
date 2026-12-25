"""Describe a plan for people: station load, the bottleneck, slack and root causes.

Pure functions over an engine problem. They describe a plan and never change it.
"""
from .planner import _conflict

TIGHT_MINUTES = 30  # An order with less slack than this is on time but at risk.


def _length(intervals):
    """Total minutes of possibly overlapping intervals."""
    total, reached = 0, None
    for start, end in sorted(intervals):
        if reached is None or start > reached:
            total += end - start
            reached = end
        elif end > reached:
            total += end - reached
            reached = end
    return total


def station_load(p, plan):
    """Working, unavailable and planned minutes for every station with a calendar.

    ``available`` is working time minus stops and other bookings.
    """
    load = {}
    for center in sorted({w.center for w in p.windows}):
        windows = [w for w in p.windows if w.center == center]
        gaps = [b for b in p.blocked if b.center == center]
        open_minutes = _length([(w.start, w.end) for w in windows])
        lost = _length([(max(w.start, b.start), min(w.end, b.end))
                        for w in windows for b in gaps if _conflict(w, b)])
        busy = sum(s.end - s.start for s in plan.values() if s.center == center)
        load[center] = {"open": open_minutes, "lost": lost, "busy": busy,
                        "available": open_minutes - lost,
                        "percent": round(100 * busy / (open_minutes - lost))
                        if open_minutes > lost else None}
    return load


def slack(p, plan):
    """Minutes between the planned finish and the deadline. Negative means late."""
    finish = {}
    for op in p.operations:
        finish[op.order] = max(finish.get(op.order, 0), plan[op.key].end)
    return {order: p.deadlines[order] - end for order, end in finish.items()}


def risk(minutes):
    return "late" if minutes < 0 else "tight" if minutes < TIGHT_MINUTES else "safe"


def critical_work(p, plan, order, reasons):
    """Operations that hold the finish of an order in place.

    Walk back from its last operation through every operation that ends exactly
    where a held one starts. Finishing earlier needs a change in this set.
    """
    last = max((op for op in p.operations if op.order == order),
               key=lambda op: (plan[op.key].end, op.key))
    found, waiting = set(), [last.key]
    while waiting:
        key = waiting.pop()
        if key not in found:
            found.add(key)
            waiting += [hold["by"] for hold in reasons[key]["holds"] if "by" in hold]
    return found


def bottleneck(p, plan, reasons):
    """The station that holds up late orders, or else the one with the highest load.

    Returns (station, basis) with basis "late" or "load". None without load, or when
    several stations share the highest load.
    """
    minutes = {}
    for order, left in slack(p, plan).items():
        if left < 0:
            for key in critical_work(p, plan, order, reasons):
                slot = plan[key]
                minutes[slot.center] = minutes.get(slot.center, 0) + slot.end - slot.start
    if minutes:
        return max(sorted(minutes), key=minutes.get), "late"
    load = {center: row["percent"] for center, row in station_load(p, plan).items()
            if row["percent"]}
    highest = [center for center, percent in load.items() if percent == max(load.values())]
    return (highest[0], "load") if len(highest) == 1 else None


def root_cause(key, reasons):
    """Follow the causes of a move back to the event that started it."""
    path = [key]
    while True:
        cause = reasons[path[-1]]["cause"]
        if cause.get("by") is None or cause["by"] in path:
            return path, cause["code"]
        path.append(cause["by"])
