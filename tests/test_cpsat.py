"""CP-SAT against the exhaustive oracle, the exact search and its own mistakes.

These tests need OR-Tools. They run when SHIFT_RESCUE_SOLVER_PATH names its
directory, and then a missing package is a failure. Without the variable they
are not part of the suite, so nothing is reported as skipped.
"""
import contextlib
import dataclasses
import io
import os
from pathlib import Path
import random
import resource
import sys
import time
import unittest
from unittest import mock

ADDON = Path(__file__).resolve().parents[1] / "addons" / "shift_rescue"
sys.path.insert(0, str(ADDON))
from engine import Operation, Problem, Slot, check_plan, solve
from engine import strategy
from engine.codec import plan_from_dict, problem_to_dict
from engine.cpsat import Search, available, load, overloaded, solve_cpsat
from engine.sample import shift
from engine.strategy import compare
from test_engine import brute
from test_strategy import worker
from workloads import line, shop, shuffled, tiny

SOLVER = os.environ.get("SHIFT_RESCUE_SOLVER_PATH")
change = dataclasses.replace


def load_tests(loader, _standard_tests, _pattern):
    suite = unittest.TestSuite()
    if SOLVER:
        for case in (OracleTest, ExactTest, PropertyTest, FalseProofTest, ProcessTest):
            suite.addTests(loader.loadTestsFromTestCase(case))
    return suite


def forced(p, limits, seconds=60, **options):
    """Compare with the exact search held back, so CP-SAT has to answer."""
    with mock.patch.object(strategy, "EXACT_NODES", 1):
        rows = list(compare(p, limits, 60_000, seconds, solver_path=SOLVER, **options))
    assert [row.limit for row in rows] == sorted(limits)
    return rows


def facts(rows):
    return [dataclasses.replace(row, elapsed_ms=0) for row in rows]


class OracleTest(unittest.TestCase):
    def test_220_tiny_instances_at_every_limit(self):
        rng = random.Random(2025)
        impossible = 0
        for case in range(220):
            p = tiny(rng)
            want = {cap: brute(p, cap) for cap in range(4)}
            search = Search(p, SOLVER)
            rows = {row.limit: row for row in forced(p, range(4))}
            for cap, metrics in want.items():
                with self.subTest(case=case, cap=cap):
                    status = "infeasible" if metrics is None else "optimal"
                    alone = search.solve(cap, 5.0, 30)
                    self.assertEqual((alone.status, alone.metrics), (status, metrics))
                    self.assertEqual((rows[cap].status, rows[cap].metrics), (status, metrics))
                    if metrics:
                        self.assertEqual(check_plan(p, alone.plan, cap), metrics)
                        self.assertEqual(alone.bounds, metrics[:2])
                impossible += metrics is None
        self.assertGreater(impossible, 100)
        self.assertLess(impossible, 780)

    def test_overdue_orders_at_every_limit(self):
        rng = random.Random(1226)
        for case in range(60):
            p = tiny(rng)
            p = change(p, deadlines={key: rng.randrange(-6, 5) for key in p.deadlines})
            search = Search(p, SOLVER)
            for row in forced(p, range(4)):
                with self.subTest(case=case, cap=row.limit):
                    want = brute(p, row.limit)
                    alone = search.solve(row.limit, 5.0, 30)
                    self.assertEqual((row.metrics, alone.metrics), (want, want))
                    self.assertEqual(row.status, "infeasible" if want is None else "optimal")

    def test_off_grid_deadlines(self):
        a = Operation("a", "x", Slot("A", 0, 30), (("A", 30), ("B", 45)))
        p = Problem((a,), {"x": 35}, (Slot("A", 0, 60), Slot("B", 0, 60)), (Slot("A", 0, 60),))
        self.assertEqual(solve_cpsat(p, 1, solver_path=SOLVER).metrics, (1, 10, 1, 0))
        overdue = change(p, deadlines={"x": -7})  # Seven minutes before the window opens.
        self.assertEqual(solve_cpsat(overdue, 1, solver_path=SOLVER).metrics, (1, 52, 1, 0))


class ExactTest(unittest.TestCase):
    def test_medium_instances_the_exact_search_can_prove(self):
        proven = 0
        for orders, seed in ((4, 1), (4, 2), (5, 3), (5, 4), (5, 5), (6, 1)):
            p = shop(orders, seed)
            limits = [0, 1, 2, 3, 4, 6]
            for row in forced(p, limits):
                want = solve(p, row.limit, 40_000)
                if want.status in ("optimal", "infeasible"):
                    proven += 1
                    with self.subTest(orders=orders, seed=seed, cap=row.limit):
                        self.assertEqual((row.status, row.metrics), (want.status, want.metrics))
                elif want.metrics:
                    self.assertLessEqual(row.metrics, want.metrics)
        self.assertGreater(proven, 25)

    def test_reference_case(self):
        rows = forced(shift(), range(5))
        self.assertEqual([(row.status, row.metrics) for row in rows], [
            ("infeasible", None), ("infeasible", None), ("optimal", (1, 60, 2, 120)),
            ("optimal", (0, 0, 3, 90)), ("optimal", (0, 0, 3, 90))])


class PropertyTest(unittest.TestCase):
    def test_a_larger_limit_is_never_worse(self):
        for p in (shop(10, 2), shop(13, 6), line(50)):
            last = None
            for row in forced(p, range(0, 13, 2), 6):
                if row.metrics:
                    self.assertEqual(check_plan(p, row.plan, row.limit), row.metrics)
                    self.assertLessEqual(row.bounds or (0, 0), row.metrics[:2])
                    if last:
                        self.assertLessEqual(row.metrics, last)
                    last = row.metrics
                else:
                    self.assertIsNone(last)
            self.assertIsNotNone(last)

    def test_input_order_changes_nothing(self):
        rng = random.Random(4)
        for p in (shift(), shop(8, 3), *(tiny(rng) for _ in range(10))):
            self.assertEqual(facts(forced(p, range(1, 6))),
                             facts(forced(shuffled(p, rng), range(1, 6))))

    def test_blocking_more_time_never_helps(self):
        rng = random.Random(17)
        for _case in range(25):
            p = tiny(rng)
            at = rng.randrange(6)
            tighter = change(p, blocked=(*p.blocked, Slot(rng.choice("AB"), at, at + 1)))
            for before, after in zip(forced(p, range(4)), forced(tighter, range(4))):
                if before.status == "infeasible":
                    self.assertEqual(after.status, "infeasible")
                elif after.metrics:
                    self.assertGreaterEqual(after.metrics, before.metrics)

    def test_repeated_runs_are_identical(self):
        # The budget runs out here, so this covers unfinished searches too.
        p = shop(20, 9)
        with mock.patch.object(strategy, "WORK_PER_SECOND", 0.005):
            runs = [facts(forced(p, range(4, 13), 60)) for _again in range(2)]
        self.assertEqual(*runs)
        self.assertTrue(all(row.reproducible for row in runs[0]))
        self.assertIn("feasible", {row.status for row in runs[0]})

    def test_an_exhausted_budget_proves_nothing(self):
        possible, impossible = shop(10, 2), change(shop(10, 2), blocked=(Slot("Pack", 0, 495),))
        seen = set()
        for work in (0.0, 0.0011, 0.002, 0.005, 0.01, 0.02):
            answer = Search(possible, SOLVER).solve(6, work, 30)
            seen.add(answer.status)
            self.assertIn(answer.status, ("unknown", "feasible", "optimal"))
            self.assertIsNone(None if answer.plan else answer.metrics)
        self.assertLessEqual({"unknown", "feasible"}, seen)
        self.assertEqual(solve_cpsat(impossible, 20, solver_path=SOLVER).status, "infeasible")

    def test_a_wall_clock_stop_is_flagged(self):
        answer = Search(shop(16, 3), SOLVER).solve(12, 100.0, 0.15)
        self.assertFalse(answer.reproducible)
        self.assertNotEqual(answer.status, "infeasible")

    def test_proven_infeasible(self):
        p = shop(10, 2)
        rows = forced(p, range(5))
        self.assertEqual([row.status for row in rows], ["infeasible"] * 4 + ["optimal"])
        for row in rows[:4]:
            self.assertEqual((row.plan, row.metrics, row.bounds), (None, None, None))
        locked = change(p, operations=tuple(
            change(op, fixed=op.key == "02-B") for op in p.operations))
        self.assertEqual(solve_cpsat(locked, 20, solver_path=SOLVER).status, "infeasible")


    def test_more_work_than_time_is_settled_by_counting(self):
        p = shop(10, 2)
        end = max(op.original.end for op in p.operations)
        short = change(p, windows=tuple(Slot(w.center, 0, end) for w in p.windows))
        # The binders keep 510 of 690 minutes. The jobs need 525.
        for stop, status in ((90, "optimal"), (180, "infeasible")):
            case = change(short, blocked=(Slot("Bind A", 60, 60 + stop),))
            self.assertEqual(overloaded(case), status == "infeasible")
            answer = solve_cpsat(case, 20, solver_path=SOLVER)
            self.assertEqual(answer.status, status)
        self.assertEqual(answer.work, 0)


class FalseProofTest(unittest.TestCase):
    """OR-Tools 9.15 can report a proof that is wrong. See docs/algorithm.md."""

    # Limit, then the best metrics known. Each plan was found by another search.
    KNOWN = ((shop(16, 3), 12, (1, 60, 11, 675)), (shop(11, 1187), 12, (0, 0, 8, 240)))

    def test_instances_that_provoked_false_proofs(self):
        for p, cap, best in self.KNOWN:
            answer = solve_cpsat(p, cap, solver_path=SOLVER)
            self.assertLessEqual(answer.metrics, best)
            self.assertEqual(answer.status, "optimal")

    def test_second_search_corrects_a_false_proof(self):
        p, stages, calls = shop(8, 3), Search._stages, []
        right = solve_cpsat(p, 6, solver_path=SOLVER)
        worse = solve_cpsat(p, 4, solver_path=SOLVER)
        self.assertLess(right.metrics, worse.metrics)

        def lying(self, cap, best, floor):
            calls.append(cap)
            if len(calls) == 1:
                return (worse.metrics, worse.plan), worse.metrics[:2], True
            return stages(self, cap, best, floor)

        with mock.patch.object(Search, "_stages", lying):
            answer = solve_cpsat(p, 6, solver_path=SOLVER)
        self.assertEqual((answer.status, answer.metrics), ("optimal", right.metrics))
        self.assertEqual(len(calls), 2)

    def test_false_infeasible_is_corrected_or_withheld(self):
        p = shop(8, 3)
        with mock.patch.object(Search, "_stages", lambda *_args: (None, None, True)):
            answer = solve_cpsat(p, 6, solver_path=SOLVER)
        self.assertEqual(answer.status, "feasible")
        self.assertEqual(check_plan(p, answer.plan, 6), answer.metrics)

    def test_unconfirmed_proof_is_not_reported(self):
        with mock.patch.object(Search, "_confirm", lambda *_args: (False, None)):
            rows = forced(shop(8, 3), range(7))
        claims = {row.status for row in rows if row.engine == "cpsat"}
        self.assertEqual(claims, {"feasible", "unknown"})

    def test_a_refuted_floor_withdraws_the_proof(self):
        p, original = shop(8, 3), Search.solve

        def lying(self, cap, work, seconds, hint=None, floor=(0, 0, 0, 0)):
            answer = original(self, cap, work, seconds, hint, floor)
            return change(answer, metrics=(9, 9, 9, 9), bounds=(9, 9)) if cap == 6 else answer

        with mock.patch.object(Search, "solve", lying), \
                contextlib.redirect_stderr(io.StringIO()) as log:
            rows = forced(p, range(7))
        self.assertIn("refutes", log.getvalue())
        self.assertEqual((rows[-1].status, rows[-1].bounds), ("feasible", None))


def cpu_of_children():
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return used.ru_utime + used.ru_stime


class ProcessTest(unittest.TestCase):
    def request(self, p, limits, seconds, **extra):
        return {"problem": problem_to_dict(p), "limits": limits, "nodes": 60_000,
                "seconds": seconds, "solver_path": SOLVER, **extra}

    def test_configured_package_is_present(self):
        self.assertTrue(available(SOLVER))
        self.assertTrue(load(SOLVER).CpSolver)

    def test_reference_case_never_loads_the_package(self):
        started = time.monotonic()
        # 200 MB of address space is not enough to load OR-Tools.
        done, rows = worker(self.request(shift(), [0, 1, 2, 3, 4], 5, memory_mb=200))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual([row["status"] for row in rows],
                         ["infeasible", "infeasible", "optimal", "optimal", "optimal"])
        self.assertEqual([row["metrics"] for row in rows],
                         [None, None, [1, 60, 2, 120], [0, 0, 3, 90], [0, 0, 3, 90]])
        self.assertEqual({row["engine"] for row in rows}, {"exact"})

    def test_progress_adds_plans_and_changes_no_answer(self):
        p, limits = shop(10, 3), [4, 7, 10]
        done, silent = worker(self.request(p, limits, 20))
        self.assertEqual(done.returncode, 0, done.stderr)
        done, rows = worker(self.request(p, limits, 20, progress=True))
        self.assertEqual(done.returncode, 0, done.stderr)
        final = {row["limit"]: row for row in rows}
        self.assertGreater(len(rows), len(final))
        for row in silent:
            for key in ("status", "metrics", "bounds", "plan"):
                self.assertEqual(final[row["limit"]][key], row[key])
        for row in rows[:-len(limits)]:
            if row["plan"]:
                self.assertEqual((row["status"], row["reproducible"]), ("feasible", False))
                self.assertEqual(check_plan(p, plan_from_dict(row["plan"]), row["limit"]),
                                 tuple(row["metrics"]))

    def test_250_operations_within_time_and_memory(self):
        p, limits = line(250), [2, 6, 12, 24, 250]
        # A machine that stalls on its disk stops every process for seconds. The CPU limit
        # holds each time. The wall limit has to hold in one of three runs.
        for _attempt in range(3):
            started, used = time.monotonic(), cpu_of_children()
            done, rows = worker(self.request(p, limits, 6))
            self.assertLess(cpu_of_children() - used, 6 + 3)
            if (wall := time.monotonic() - started) < 6 + 5:
                break
        self.assertLess(wall, 6 + 5)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([row["limit"] for row in rows], limits)
        self.assertIn(rows[-1]["status"], ("feasible", "optimal"))
        for row in rows:
            if row["plan"]:
                self.assertEqual(check_plan(p, plan_from_dict(row["plan"]), row["limit"]),
                                 tuple(row["metrics"]))


if __name__ == "__main__":
    unittest.main()
