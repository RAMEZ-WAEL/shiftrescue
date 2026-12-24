"""Baseline, bounded improvement, explanations, codec and worker limits."""
import dataclasses
import json
from pathlib import Path
import random
import subprocess
import sys
import time
import unittest

ADDON = Path(__file__).resolve().parents[1] / "addons" / "shift_rescue"
sys.path.insert(0, str(ADDON))
from engine import Operation, Problem, Slot, check_plan, solve
from engine.baseline import delay_in_place
from engine.codec import plan_from_dict, plan_to_dict, problem_from_dict, problem_to_dict
from engine.explain import explain
from engine.improve import improve, recover
from engine.sample import shift

change = dataclasses.replace


def random_problem(rng, orders, step=1):
    """Two binders and one packer. The original schedule itself is feasible."""
    ops, due, free = [], {}, {"A": 0, "B": 0, "P": 0}
    for i in range(orders):
        center = rng.choice("AB")
        length = rng.choice((1, 2))
        start = free[center]
        free[center] = start + length
        bind = Slot(center, start, start + length)
        pack = max(free["P"], bind.end)
        free["P"] = pack + 1
        ops.append(Operation(f"{i}b", str(i), bind, tuple(sorted({(center, length), (
            "B" if center == "A" else "A", rng.choice((1, 2)))}))))
        ops.append(Operation(f"{i}p", str(i), Slot("P", pack, pack + 1), (("P", 1),), (f"{i}b",)))
        due[str(i)] = pack + 1 + rng.randrange(2)
    end = max(free.values()) + 4
    return Problem(tuple(ops), due, tuple(Slot(c, 0, end) for c in "ABP"),
                   (Slot("A", 1, 3),), step)


class BaselineTest(unittest.TestCase):
    def test_reference_case(self):
        plan = delay_in_place(shift())
        self.assertEqual(plan["102-B"], Slot("Bind A", 150, 210))
        self.assertEqual(plan["102-P"], Slot("Pack", 210, 240))
        self.assertEqual(check_plan(shift(), plan, 6), (1, 90, 2, 180))

    def test_no_disruption_changes_nothing(self):
        p = shift(0)
        self.assertEqual(delay_in_place(p), {op.key: op.original for op in p.operations})

    def test_gives_up_when_a_locked_slot_is_lost(self):
        self.assertIsNone(delay_in_place(change(shift(), blocked=(Slot("Bind A", 0, 15),))))

    def test_gives_up_when_the_shift_is_too_short(self):
        self.assertIsNone(delay_in_place(shift(165)))

    def test_random_plans_are_valid(self):
        rng = random.Random(7)
        for _case in range(60):
            p = random_problem(rng, 4)
            plan = delay_in_place(p)
            if plan is not None:
                check_plan(p, plan, len(p.operations))


class RecoverTest(unittest.TestCase):
    def test_small_cases_stay_exact(self):
        for cap in range(5):
            self.assertEqual(recover(shift(), cap), solve(shift(), cap, 50_000))

    def test_improvement_never_beats_the_proven_optimum(self):
        rng, matched = random.Random(11), 0
        for case in range(40):
            p = random_problem(rng, 3)
            cap = rng.randrange(2, 5)
            best = solve(p, cap)
            self.assertEqual(best.status, "optimal" if best.plan else "infeasible")
            start = delay_in_place(p)
            if start is None or best.plan is None:
                continue
            try:
                check_plan(p, start, cap)
            except ValueError:
                continue
            with self.subTest(case=case):
                local = improve(p, cap, start, 50_000)
                self.assertEqual(local.status, "feasible")
                self.assertEqual(check_plan(p, local.plan, cap), local.metrics)
                self.assertGreaterEqual(local.metrics, best.metrics)
                self.assertLessEqual(local.metrics, check_plan(p, start, cap))
                matched += local.metrics == best.metrics
        self.assertGreater(matched, 10)

    def test_limit_is_reported_and_deterministic(self):
        p = random_problem(random.Random(8), 12)
        first, second = recover(p, 4, 20_000), recover(p, 4, 20_000)
        self.assertEqual(first, second)
        self.assertEqual(first.status, "feasible")
        self.assertLessEqual(first.nodes, 20_000)
        # The delay policy needs 18 changes here. The bounded search respects 4.
        self.assertEqual(check_plan(p, delay_in_place(p), 24)[2], 18)
        self.assertEqual(check_plan(p, first.plan, 4)[2], 4)

    def test_no_plan_inside_the_limit_stays_unknown(self):
        result = recover(random_problem(random.Random(3), 12), 4, 4_000)
        self.assertEqual((result.status, result.plan), ("unknown", None))

    def test_larger_limit_is_never_worse(self):
        p, seeds, last = random_problem(random.Random(5), 10), [], None
        for cap in range(0, 9):
            result = recover(p, cap, 3_000, seeds=seeds)
            if result.plan is not None:
                seeds.append(result.plan)
                if last is not None:
                    self.assertLessEqual(result.metrics, last)
                last = result.metrics
        self.assertIsNotNone(last)

    def test_stop_signal(self):
        p = random_problem(random.Random(3), 12)
        polls = iter((False, True))
        self.assertEqual(solve(p, 8, 100_000, lambda: next(polls)).nodes, 256)
        self.assertEqual(solve(p, 8, 100_000, lambda: True).status, "unknown")


class ExplainTest(unittest.TestCase):
    def test_three_changes(self):
        p = shift()
        reasons = explain(p, solve(p, 3).plan, p.blocked)
        self.assertEqual(reasons["102-B"]["cause"], {"code": "outage"})
        self.assertEqual(reasons["103-B"]["cause"], {"code": "station", "by": "102-B"})
        self.assertEqual(reasons["103-P"]["cause"], {"code": "predecessor", "by": "103-B"})
        self.assertEqual(reasons["101-B"]["cause"], {"code": "fixed"})
        self.assertIn({"code": "release"}, reasons["102-B"]["holds"])


class CodecTest(unittest.TestCase):
    def test_round_trip(self):
        rng = random.Random(1)
        for p in [shift(), *(random_problem(rng, 3) for _ in range(10))]:
            self.assertEqual(problem_from_dict(json.loads(json.dumps(problem_to_dict(p)))), p)
        plan = solve(shift(), 3).plan
        self.assertEqual(plan_from_dict(json.loads(json.dumps(plan_to_dict(plan)))), plan)


class WorkerTest(unittest.TestCase):
    def call(self, problem, limits, nodes, seconds):
        started = time.monotonic()
        done = subprocess.run(
            [sys.executable, "-I", "-B", str(ADDON / "engine" / "worker.py")], text=True,
            input=json.dumps({"problem": problem_to_dict(problem), "limits": limits,
                              "nodes": nodes, "seconds": seconds}), capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return [json.loads(line) for line in done.stdout.splitlines()], time.monotonic() - started

    def test_reference_case(self):
        rows, _elapsed = self.call(shift(), [0, 1, 2, 3, 4], 60_000, 5)
        self.assertEqual([row["status"] for row in rows],
                         ["infeasible", "infeasible", "optimal", "optimal", "optimal"])
        self.assertEqual(rows[2]["metrics"], [1, 60, 2, 120])
        self.assertEqual(rows[3]["metrics"], [0, 0, 3, 90])

    def test_wall_clock_limit(self):
        p = random_problem(random.Random(3), 15)
        rows, elapsed = self.call(p, [6, 7, 8], 50_000_000, 2)
        self.assertLess(elapsed, 4)
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertIn(row["status"], ("feasible", "unknown"))
            if row["plan"]:
                check_plan(p, plan_from_dict(row["plan"]), row["limit"])


if __name__ == "__main__":
    unittest.main()
