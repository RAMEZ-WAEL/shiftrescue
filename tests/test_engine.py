"""Public reference contract. Run with python3 -m unittest discover -s tests -v."""
import dataclasses
import itertools
import random
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addons" / "shift_rescue"))
from engine import Operation, Problem, Slot, check_plan, solve
from engine.sample import shift
from workloads import tiny

change = dataclasses.replace


def brute(p, cap):
    """Independent tiny oracle, enumerating resource/time occupancy as sets."""
    calendar = {}
    for w in p.windows:
        calendar.setdefault(w.center, set()).update(range(w.start, w.end))
    for stop in p.blocked:
        calendar[stop.center].difference_update(range(stop.start, stop.end))
    options = []
    for op in p.operations:
        row = []
        for center, length in op.durations:
            for start in sorted(calendar[center]):
                if start % p.step or start < op.release:
                    continue
                slot = Slot(center, start, start + length)
                # Each placement has to fit one contiguous calendar window.
                if not any(center == w.center and w.start <= start and slot.end <= w.end
                           for w in p.windows):
                    continue
                if op.fixed and slot != op.original:
                    continue
                bits = set(range(start, start + length))
                if bits.issubset(calendar[center]):
                    row.append((slot, {(center, t) for t in bits}))
        options.append(row)
    best = None
    for assignment in itertools.product(*options):
        cells = [square for _, footprint in assignment for square in footprint]
        if len(set(cells)) != len(cells):
            continue
        chosen = {op.key: a[0] for op, a in zip(p.operations, assignment)}
        if any(chosen[dep].end > chosen[op.key].start
               for op in p.operations for dep in op.after):
            continue
        changes = sum(chosen[x.key] != x.original for x in p.operations)
        if changes > cap:
            continue
        drift = sum(abs(chosen[x.key].start - x.original.start) for x in p.operations)
        late = []
        for order, due in p.deadlines.items():
            end = max(chosen[x.key].end for x in p.operations if x.order == order)
            if end > due:
                late.append(end - due)
        candidate = (len(late), sum(late), changes, drift)
        if best is None or candidate < best:
            best = candidate
    return best


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.p = shift()

    def test_original_schedule(self):
        self.assertEqual(solve(shift(0), 0).metrics, (0, 0, 0, 0))

    def test_one_change_insufficient(self):
        self.assertEqual(solve(self.p, 1).status, 'infeasible')

    def test_two_changes(self):
        r = solve(self.p, 2)
        self.assertEqual(r.status, 'optimal')
        self.assertEqual(r.metrics, (1, 60, 2, 120))
        self.assertEqual(r.plan['102-P'], Slot('Pack', 180, 210))
        self.assertEqual(r.plan['103-B'], Slot('Bind B', 60, 120))

    def test_three_changes(self):
        r = solve(self.p, 3)
        self.assertEqual(r.metrics, (0, 0, 3, 90))
        self.assertEqual(r.plan['102-B'], Slot('Bind B', 60, 120))
        self.assertEqual(r.plan['103-B'], Slot('Bind B', 120, 180))
        self.assertEqual(r.plan['103-P'], Slot('Pack', 180, 210))

    def test_deterministic_permutation(self):
        self.assertEqual(solve(self.p, 3), solve(change(
            self.p, operations=self.p.operations[::-1], windows=self.p.windows[::-1]), 3))

    def test_frozen_conflict(self):
        bad = change(self.p, blocked=(Slot('Bind A', 0, 15),))
        self.assertEqual(solve(bad, 6).status, 'infeasible')

    def test_release_later_than_shift(self):
        bad = change(self.p, operations=self.p.operations[:-1] + (
            change(self.p.operations[-1], release=240),))
        self.assertEqual(solve(bad, 6).status, 'infeasible')

    def test_touching_boundaries(self):
        self.assertEqual(solve(change(self.p, blocked=(Slot('Pack', 90, 120),)), 0).metrics,
                         (0, 0, 0, 0))

    def test_nonpreemptive_break(self):
        a = Operation('a', 'x', Slot('A', 0, 60), (('A', 60),))
        p = Problem((a,), {'x': 80}, (Slot('A', 0, 30), Slot('A', 45, 90)))
        self.assertEqual(solve(p, 1).status, 'infeasible')

    def test_different_alternative_duration(self):
        a = Operation('a', 'x', Slot('A', 0, 30), (('A', 30), ('B', 45)))
        p = Problem((a,), {'x': 35}, (Slot('A', 0, 60), Slot('B', 0, 60)),
                    (Slot('A', 0, 60),))
        self.assertEqual(solve(p, 1).metrics, (1, 10, 1, 0))

    def test_duplicate_operation(self):
        with self.assertRaisesRegex(ValueError, 'unique'):
            solve(change(self.p, operations=self.p.operations * 2), 4)

    def test_cycle(self):
        ops = (change(self.p.operations[0], after=('101-P',)),) + self.p.operations[1:]
        with self.assertRaisesRegex(ValueError, 'Cyclic'):
            solve(change(self.p, operations=ops), 5)

    def test_incomplete_plan(self):
        with self.assertRaisesRegex(ValueError, 'every operation'):
            check_plan(self.p, {}, 4)

    def test_reject_double_booking(self):
        plan = solve(self.p, 3).plan
        plan['103-B'] = plan['102-B']
        with self.assertRaisesRegex(ValueError, 'double-booked'):
            check_plan(self.p, plan, 5)

    def test_reject_precedence_violation(self):
        plan = solve(self.p, 3).plan
        plan['103-P'] = Slot('Pack', 90, 120)
        with self.assertRaisesRegex(ValueError, 'Precedence'):
            check_plan(self.p, plan, 4)

    def test_reject_changed_frozen_job(self):
        plan = solve(self.p, 3).plan
        plan['101-P'] = Slot('Pack', 90, 120)
        with self.assertRaisesRegex(ValueError, 'Fixed'):
            check_plan(self.p, plan, 4)

    def test_reject_outage_overlap(self):
        with self.assertRaisesRegex(ValueError, 'blocked'):
            check_plan(self.p, {x.key: x.original for x in self.p.operations}, 0)

    def test_reject_excessive_changes(self):
        with self.assertRaisesRegex(ValueError, 'Too many'):
            check_plan(self.p, solve(self.p, 3).plan, 2)

    def test_limit_without_incumbent(self):
        self.assertEqual(solve(self.p, 3, 1).status, 'unknown')

    def test_limit_with_incumbent(self):
        r = solve(self.p, 3, 7)
        self.assertEqual(r.status, 'feasible')
        self.assertEqual(check_plan(self.p, r.plan, 3), r.metrics)

    def test_bad_inputs(self):
        for bad in (change(self.p, step=0), change(self.p, step=14),
                    change(self.p, deadlines={'101': 1}), change(self.p, operations=()),
                    change(self.p, blocked=(Slot('Fake', 0, 60),))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                solve(bad, 3)

    def test_real_fixture_against_exhaustive_oracle(self):
        for cap in (1, 2, 3, 4):
            with self.subTest(cap=cap):
                self.assertEqual(solve(self.p, cap).metrics, brute(self.p, cap))

    def test_100_seeded_tiny_instances_against_oracle(self):
        rng = random.Random(996)
        for case in range(100):
            ops = []
            for i in range(3):
                choices = (('A', 1), ('B', rng.choice([1, 2])))
                deps = (str(i-1),) if i and rng.randrange(2) else ()
                ops.append(Operation(str(i), str(i // 2), Slot('A', i, i+1), choices,
                                     deps, rng.randrange(2), rng.randrange(5) == 0))
            p = Problem(tuple(ops), {'0':rng.randrange(1, 6), '1':rng.randrange(1, 6)},
                        (Slot('A', 0, 4), Slot('B', 0, 4)),
                        (Slot(rng.choice('AB'), 1, 2),), 1)
            cap = rng.randrange(4)
            with self.subTest(case=case):
                want = brute(p, cap)
                r = solve(p, cap)
                self.assertEqual(r.metrics, want)
                self.assertEqual(r.status, 'infeasible' if want is None else 'optimal')

    def test_overdue_orders_against_oracle(self):
        """A deadline before the window makes the order late in every plan, by its full delay."""
        rng = random.Random(1225)
        for case in range(120):
            p = tiny(rng)
            p = change(p, deadlines={key: rng.randrange(-6, 5) for key in p.deadlines})
            for cap in range(4):
                with self.subTest(case=case, cap=cap):
                    want, r = brute(p, cap), solve(p, cap)
                    self.assertEqual(r.metrics, want)
                    self.assertEqual(r.status, 'infeasible' if want is None else 'optimal')


if __name__ == "__main__":
    unittest.main()
