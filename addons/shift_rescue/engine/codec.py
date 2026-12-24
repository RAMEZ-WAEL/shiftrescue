"""Lossless JSON form of a problem and its plans."""
from .planner import Operation, Problem, Slot


def slot_to_list(slot):
    return [slot.center, slot.start, slot.end]


def plan_to_dict(plan):
    return {key: slot_to_list(slot) for key, slot in sorted(plan.items())}


def plan_from_dict(data):
    return {key: Slot(*row) for key, row in data.items()}


def problem_to_dict(p):
    return {
        "operations": [{
            "key": op.key, "order": op.order, "original": slot_to_list(op.original),
            "durations": [list(row) for row in op.durations], "after": list(op.after),
            "release": op.release, "fixed": op.fixed,
        } for op in p.operations],
        "deadlines": dict(p.deadlines),
        "windows": [slot_to_list(s) for s in p.windows],
        "blocked": [slot_to_list(s) for s in p.blocked],
        "step": p.step,
    }


def problem_from_dict(data):
    return Problem(
        tuple(Operation(
            row["key"], row["order"], Slot(*row["original"]),
            tuple((center, length) for center, length in row["durations"]),
            tuple(row["after"]), row["release"], row["fixed"],
        ) for row in data["operations"]),
        dict(data["deadlines"]),
        tuple(Slot(*row) for row in data["windows"]),
        tuple(Slot(*row) for row in data["blocked"]),
        data["step"],
    )
