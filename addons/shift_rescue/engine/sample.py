"""Synthetic bookbinding shift. Zero minutes is 08:00 local time."""
from .planner import Operation, Problem, Slot


def shift(outage_minutes=90):
    pack = (("Pack", 30),)
    ops = (
        Operation("101-B", "101", Slot("Bind A", 0, 60), (("Bind A", 60),), fixed=True),
        Operation("101-P", "101", Slot("Pack", 60, 90), pack, ("101-B",), fixed=True),
        Operation("102-B", "102", Slot("Bind A", 60, 120),
                  (("Bind A", 60), ("Bind B", 60)), release=60),
        Operation("102-P", "102", Slot("Pack", 120, 150), pack, ("102-B",)),
        Operation("103-B", "103", Slot("Bind B", 60, 120), (("Bind B", 60),), release=60),
        Operation("103-P", "103", Slot("Pack", 150, 180), pack, ("103-B",)),
    )
    return Problem(ops, {"101": 90, "102": 150, "103": 210},
                   tuple(Slot(c, 0, 240) for c in ("Bind A", "Bind B", "Pack")),
                   (Slot("Bind A", 60, 60 + outage_minutes),) if outage_minutes else ())
