"""Size limits, the fallback without OR-Tools and the worker contract."""
import contextlib
import dataclasses
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ADDON = Path(__file__).resolve().parents[1] / "addons" / "shift_rescue"
sys.path.insert(0, str(ADDON))
from engine import Slot, check_plan, check_problem, solve
from engine.baseline import delay_in_place
from engine.codec import plan_from_dict, plan_to_dict, problem_from_dict, problem_to_dict
from engine.cpsat import available
from engine.improve import recover
from engine.sample import shift
from engine.strategy import _spread, compare
from workloads import line, shop

change = dataclasses.replace


def worker(request, timeout=60):
    done = subprocess.run([sys.executable, "-I", "-B", str(ADDON / "engine" / "worker.py")],
                          input=json.dumps(request), text=True, capture_output=True, timeout=timeout)
    return done, [json.loads(line) for line in done.stdout.splitlines()]


class SizeTest(unittest.TestCase):
    def test_checker_baseline_and_codec_accept_250_operations(self):
        p = line(250)
        started = time.process_time()
        plan = delay_in_place(p)
        metrics = check_plan(p, plan, 250)
        self.assertLess(time.process_time() - started, 1)
        self.assertGreater(metrics[2], 0)
        self.assertEqual(problem_from_dict(json.loads(json.dumps(problem_to_dict(p)))), p)
        self.assertEqual(plan_from_dict(plan_to_dict(plan)), plan)

    def test_251_operations_are_refused(self):
        for call in (check_problem, lambda p: check_problem(p, cpsat=True), delay_in_place,
                     lambda p: check_plan(p, {}, 0)):
            with self.assertRaisesRegex(ValueError, "maximum 250"):
                call(line(251))

    def test_exact_search_keeps_its_limit(self):
        with self.assertRaisesRegex(ValueError, "maximum 32"):
            solve(line(33), 2)

    def test_check_problem_depends_on_the_available_search(self):
        check_problem(line(32), cpsat=False)
        check_problem(line(33), cpsat=True)
        with self.assertRaisesRegex(ValueError, "maximum 32"):
            check_problem(line(33), cpsat=False)
        fine = change(shift(), step=1, windows=tuple(
            Slot(w.center, 0, 1440) for w in shift().windows))
        check_problem(fine, cpsat=True)
        with self.assertRaisesRegex(ValueError, "horizon"):
            check_problem(fine, cpsat=False)
        with self.assertRaisesRegex(ValueError, "grid"):
            check_problem(change(shift(), step=14), cpsat=True)

    def test_check_problem_reads_the_configured_directory(self):
        name = "SHIFT_RESCUE_SOLVER_PATH"
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {name: folder}), \
                    self.assertRaisesRegex(ValueError, "maximum 32"):
                check_problem(line(250))
            package = Path(folder) / "ortools" / "sat" / "python"
            package.mkdir(parents=True)
            (package / "cp_model.py").write_text("raise AssertionError('must not be imported')\n")
            with mock.patch.dict(os.environ, {name: folder}):
                check_problem(line(250))
        with mock.patch.dict(os.environ, {name: ""}), self.assertRaisesRegex(ValueError, "maximum 32"):
            check_problem(line(33))


class FallbackTest(unittest.TestCase):
    """Without OR-Tools the engine behaves as it did before."""

    def test_same_answers_as_the_local_search(self):
        p, plans = shop(10, 2), []
        for row in compare(p, [0, 4, 8, 12], 20_000, 60):
            want = recover(p, row.limit, 20_000, seeds=plans)
            if want.plan:
                plans.append(want.plan)
            self.assertEqual((row.status, row.metrics, row.plan, row.nodes),
                             (want.status, want.metrics, want.plan, want.nodes))
            self.assertEqual(row.engine, "exact" if want.status in ("optimal", "infeasible")
                             else "local")
            self.assertEqual(row.bounds, want.metrics[:2] if want.status == "optimal" else None)
            self.assertTrue(row.reproducible)

    def test_large_selection_is_reported_honestly(self):
        p = line(60)
        needed = check_plan(p, delay_in_place(p), 60)[2]
        rows = list(compare(p, [2, needed], 10_000, 5))
        self.assertEqual([(row.status, row.engine) for row in rows],
                         [("unknown", "local"), ("feasible", "local")])
        self.assertEqual(rows[1].metrics, check_plan(p, rows[1].plan, needed))

    def test_missing_or_broken_package(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertFalse(available(empty))
            self.assertFalse(available(None))
            package = Path(empty) / "ortools" / "sat" / "python"
            package.mkdir(parents=True)
            (package / "cp_model.py").write_text("raise ImportError('wrong platform')\n")
            self.assertTrue(available(empty))
            done, rows = worker({"problem": problem_to_dict(shop(10, 2)), "limits": [8],
                                 "nodes": 60_000, "seconds": 20, "solver_path": empty})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("wrong platform", done.stderr)
        self.assertEqual([(row["status"], row["engine"]) for row in rows], [("feasible", "local")])

    def test_clock_stop_is_flagged(self):
        ticks = iter(range(10_000))
        with contextlib.redirect_stderr(io.StringIO()):
            rows = list(compare(shop(10, 2), [8], 1_000_000, 3, clock=lambda: next(ticks)))
        self.assertFalse(rows[0].reproducible)
        self.assertIn(rows[0].status, ("feasible", "unknown"))

    def test_order_of_limits(self):
        self.assertEqual(_spread([3]), [3])
        self.assertEqual(_spread([1, 2]), [2, 1])
        self.assertEqual(_spread([0, 1, 2, 3, 4]), [4, 0, 2, 1, 3])
        for size in range(1, 20):
            self.assertEqual(sorted(_spread(list(range(size)))), list(range(size)))


class ContractTest(unittest.TestCase):
    def test_row_keys_and_old_requests(self):
        done, rows = worker({"problem": problem_to_dict(shift()), "limits": [1, 3],
                             "nodes": 60_000, "seconds": 5})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([row["limit"] for row in rows], [1, 3])
        for row in rows:
            self.assertEqual(set(row), {"limit", "status", "metrics", "nodes", "elapsed_ms", "plan",
                                        "engine", "bounds", "reproducible"})
        self.assertEqual((rows[0]["status"], rows[0]["bounds"]), ("infeasible", None))
        self.assertEqual((rows[1]["bounds"], rows[1]["engine"]), ([0, 0], "exact"))

    def test_seeds_are_used_and_bad_seeds_ignored(self):
        p = shop(10, 2)
        good = recover(p, 12, 60_000).plan
        bad = {**good, "00-B": Slot("Pack", 0, 45)}
        done, rows = worker({
            "problem": problem_to_dict(p), "limits": [12], "nodes": 1, "seconds": 5,
            "seeds": [plan_to_dict(bad), plan_to_dict(good)]})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertLessEqual(tuple(rows[0]["metrics"]), check_plan(p, good, 12))

    def test_memory_limit_is_applied(self):
        done, rows = worker({"problem": problem_to_dict(shift()), "limits": [3], "nodes": 60_000,
                             "seconds": 5, "memory_mb": 1})
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
