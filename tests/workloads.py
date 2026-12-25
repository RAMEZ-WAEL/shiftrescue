"""Seeded instances shared by the engine tests. Not a test module."""
import dataclasses
import random

from engine import Operation, Problem, Slot


def tiny(rng):
    """Three operations, two shifts with a break, a stop, uneven stations."""
    ops, starts = [], {"A": 0, "B": 0}
    for i in range(3):
        home = rng.choice("AB")
        length = rng.choice((1, 1, 2))
        start = starts[home]
        starts[home] = start + length + rng.randrange(2)
        choices = [(home, length)]
        if rng.randrange(3):
            choices.append(("B" if home == "A" else "A", rng.choice((1, 2, 3))))
        rng.shuffle(choices)
        after = (str(i - 1),) if i and rng.randrange(3) == 0 else ()
        ops.append(Operation(str(i), str(i // 2), Slot(home, start, start + length), tuple(choices),
                             after, rng.choice((0, 0, 1, 3)), rng.randrange(6) == 0))
    split = rng.randrange(3, 5)
    windows = tuple(slot for c in "AB" for slot in (Slot(c, 0, split), Slot(c, split + 1, 8)))
    blocked = tuple(Slot(rng.choice("AB"), at, at + rng.choice((1, 2)))
                    for at in rng.sample(range(6), rng.randrange(1, 3)))
    return Problem(tuple(ops), {key: rng.randrange(1, 7) for key in {op.order for op in ops}},
                   windows, blocked, 1)


def shop(orders, seed):
    """A stop on one of two binders with one packer behind them, on a 15-minute grid."""
    rng = random.Random(seed)
    free, ops, due = {"Bind A": 0, "Bind B": 0, "Pack": 0}, [], {}
    for i in range(orders):
        center = "Bind A" if i % 2 == 0 else "Bind B"
        length = rng.choice((45, 60))
        bind = Slot(center, free[center], free[center] + length)
        free[center] = bind.end + rng.choice((0, 15))
        pack = max(free["Pack"], bind.end)
        free["Pack"] = pack + 15
        ops.append(Operation(f"{i:02d}-B", f"{i:02d}", bind,
                             (("Bind A", length), ("Bind B", length))))
        ops.append(Operation(f"{i:02d}-P", f"{i:02d}", Slot("Pack", pack, pack + 15),
                             (("Pack", 15),), (f"{i:02d}-B",)))
        due[f"{i:02d}"] = pack + 15 + rng.choice((15, 45, 90))
    end = max(free.values()) + 150
    return Problem(tuple(ops), due, tuple(Slot(c, 0, end) for c in free),
                   (Slot("Bind A", 60, 150),), 15)


def shuffled(p, rng):
    """The same problem with every sequence in another order."""
    def mix(values):
        return tuple(rng.sample(list(values), len(values)))
    return dataclasses.replace(
        p, operations=mix([dataclasses.replace(op, durations=mix(op.durations), after=mix(op.after))
                           for op in p.operations]),
        deadlines=dict(mix(p.deadlines.items())), windows=mix(p.windows), blocked=mix(p.blocked))


def line(count):
    """A long feasible schedule on five stations, one order for each operation."""
    ops = tuple(Operation(f"{i:03d}", f"{i:03d}", Slot(f"S{i % 5}", i // 5 * 30, i // 5 * 30 + 30),
                          tuple((f"S{c}", 30) for c in range(5))) for i in range(count))
    end = (count // 5 + 20) * 30
    return Problem(ops, {op.key: op.original.end for op in ops},
                   tuple(Slot(f"S{c}", 0, end) for c in range(5)), (Slot("S0", 30, 90),), 15)
