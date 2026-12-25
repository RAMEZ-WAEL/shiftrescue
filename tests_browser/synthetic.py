"""An invented answer of get_workspace, for the sizes and states a demo cannot reach quickly.

The shape follows models/workspace.py. The journeys serve it through route
interception, so the page under test is the real one and Odoo stores nothing.
"""
from datetime import datetime, timedelta

DAY = datetime(2027, 3, 1)  # A Monday, winter time. 05:00 UTC is 06:00 in the plant.
STATIONS = ("Press 1", "Press 2", "Folder 1", "Folder 2", "Binder 1", "Binder 2", "Packing line")
STAGES = (("Print", (0, 1), 60), ("Fold", (2, 3), 30), ("Bind", (4, 5), 60), ("Pack", (6,), 15))
SHIFTS = ((5 * 60, 13 * 60), (13 * 60 + 30, 21 * 60))  # Minutes of a UTC day.
LIMITS = (0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60)


def when(minutes):
    return (DAY + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")


def fit(start, length):
    """First start inside one shift."""
    while True:
        day, inside = divmod(start, 1440)
        for first, last in SHIFTS:
            if max(inside, first) + length <= last:
                return day * 1440 + max(inside, first)
        start = (day + 1) * 1440


def schedule(operations, held=0):
    """Every operation in turn on its first free station. ``held`` delays Binder 1."""
    free, ready, slots = {4: held}, {}, {}
    for number in range(operations):
        order, stage = divmod(number, len(STAGES))
        _name, centers, length = STAGES[stage]
        start, center = min((fit(max(free.get(c, 0), ready.get(order, 0)), length), c)
                            for c in centers)
        free[center] = ready[order] = start + length
        slots[number] = (center, start, start + length)
    return slots


def key(prefix, number):
    return f"{prefix}:{number + 1:08d}"


def load(slots):
    days = max(end for _center, _start, end in slots.values()) // 1440 + 1
    available = days * sum(last - first for first, last in SHIFTS)
    busy = [sum(end - start for c, start, end in slots.values() if c == center)
            for center in range(len(STATIONS))]
    return {key("wc", center): {"available": available, "busy": minutes, "lost": 0,
                                "percent": round(100 * minutes / available)}
            for center, minutes in enumerate(busy)}


def option(number, kind, limit, original, target, dues):
    """The first ``limit`` moves of the recovery, as one compared plan."""
    moved = [n for n in original if original[n] != target[n]][:limit]
    plan = {n: target[n] if n in moved else original[n] for n in original}
    finish = {}
    for n, (_center, _start, end) in plan.items():
        finish[n // 4] = max(finish.get(n // 4, 0), end)
    late = {order: max(0, end - dues[order]) for order, end in finish.items()}
    count = sum(1 for minutes in late.values() if minutes)
    labels = {"feasible": "Best found, not proven", "infeasible": "Proven impossible"}
    status = "infeasible" if limit < 10 else "feasible"
    row = {
        "id": number, "kind": kind, "limit": limit, "name": f"At most {limit} changes",
        "status": status, "status_label": labels[status], "late_orders": 0, "late_minutes": 0,
        "changes": 0, "drift": 0, "nodes": 1200, "elapsed_ms": 1500.0, "digest": False,
        "engine": "cpsat", "reproducible": False, "bounds": False, "slots": False,
        "orders": False, "next": False, "stations": False, "bottleneck": False}
    if status == "infeasible":
        return row
    return {
        **row, "late_orders": count, "late_minutes": sum(late.values()), "changes": len(moved),
        "digest": "synthetic", "bounds": [max(0, count - 1), max(0, sum(late.values()) - 60)],
        "slots": {key("wo", n): {
            "center": key("wc", center), "start": when(start), "end": when(end),
            "changed": n in moved, "reason": "Its original slot falls in the outage."
            if n in moved else "Keeps its original slot.",
            "root": "Chain: a station stop, then JOB/001 - Bind, then JOB/002 - Bind."
            if n in moved[1:] else ""} for n, (center, start, end) in plan.items()},
        "orders": {key("mo", order): {
            "finish": when(end), "late_minutes": late[order], "slack": dues[order] - end,
            "risk": "late" if late[order] else "tight" if dues[order] - end < 30 else "safe",
        } for order, end in finish.items()},
        "stations": load(plan),
        "bottleneck": {"center": key("wc", 4), "basis": "load",
                       "text": "Binder 1 has the highest load."}}


def workspace(operations=250):
    """A finished comparison of ``operations`` work orders on seven stations."""
    original, target = schedule(operations), schedule(operations, held=5 * 60 + 240)
    orders = range((operations + 3) // 4)
    dues = {order: max(end for n, (_c, _s, end) in original.items() if n // 4 == order)
            + (15, 60, 180, 360)[order % 4] for order in orders}
    days = max(end for _center, _start, end in [*original.values(), *target.values()]) // 1440 + 1
    stop = {"center": key("wc", 4), "start": when(5 * 60), "end": when(9 * 60), "native": False}
    windows = [{"start": when(day * 1440 + first), "end": when(day * 1440 + last)}
               for day in range(days) for first, last in SHIFTS]
    options = [option(100 + index, "search", limit, original, target, dues)
               for index, limit in enumerate(LIMITS)]
    return {
        "scenario": {
            "id": 1, "name": "SR/SYNTH", "state": "simulated", "state_label": "Compared",
            "reason": "Binder 1 stopped for a motor repair", "company": "Synthetic Print",
            "decision_note": "", "changes": [], "conflicts": [], "periods": [],
            "outage": {"center_id": 5, "center": "Binder 1", "start": stop["start"],
                       "end": stop["end"]},
            "horizon": {"start": when(5 * 60), "end": when(days * 1440)},
            "step": 15, "max_changes": LIMITS[-1], "submitted_by": False, "submitted_at": False,
            "approved_by": False, "approved_at": False, "applied_by": False, "applied_at": False,
            "revision_of": False},
        "permissions": {name: name in ("edit", "simulate", "submit", "native") for name in (
            "edit", "simulate", "submit", "approve", "reject", "apply", "revise", "native",
            "own_proposal")},
        "lines": [{
            "id": n + 1, "workorder_id": n + 1, "name": f"JOB/{n // 4 + 1:03d} - {STAGES[n % 4][0]}",
            "locked": False, "center": STATIONS[center], "start": when(start), "end": when(end),
            "due": when(dues[n // 4])} for n, (center, start, end) in original.items()],
        "run": {
            "id": 1, "number": 1, "status": "done", "error": False,
            "input_version": "synthetic000", "captured_at": when(0), "node_limit": 60000,
            "time_limit": 60, "limits": list(LIMITS), "what_if": False, "stations": load(original),
            "stops": [stop], "extra": [], "running": [], "elapsed_ms": 9000.0,
            "tz": "Europe/Brussels", "step": 15, "outage": stop,
            "horizon": {"start": when(5 * 60), "end": when(days * 1440)},
            "centers": [{"key": key("wc", center), "id": center + 1, "name": name,
                         "windows": windows, "blocked": []}
                        for center, name in enumerate(STATIONS)],
            "operations": [{
                "key": key("wo", n), "workorder_id": n + 1, "name": STAGES[n % 4][0],
                "order": key("mo", n // 4), "production_id": n // 4 + 1,
                "order_name": f"JOB/{n // 4 + 1:03d}", "center": key("wc", center),
                "start": when(start), "end": when(end), "fixed": False, "fixed_reason": False,
                "release": False, "after": [key("wo", n - 1)] if n % 4 else [],
                "due": when(dues[n // 4])} for n, (center, start, end) in original.items()],
            "orders": [{"key": key("mo", order), "id": order + 1, "name": f"JOB/{order + 1:03d}",
                        "product": "Workbook, 64 pages", "due": when(dues[order])}
                       for order in orders],
            "candidates": [*options, option(99, "baseline", operations, original, target, dues)]},
        "selected_candidate_id": False, "result": False,
        "events": [{"id": 1, "at": when(0), "by": "Pat Planner", "message": "Comparison finished.",
                    "state": "Compared"}]}
