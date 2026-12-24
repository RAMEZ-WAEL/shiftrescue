"""Measure the bounded search against the delay-in-place policy.

Deterministic workloads, node limits as in the addon, wall times from this
machine. Writes JSON to the path given, prints a Markdown table.
"""
import json
from pathlib import Path
import platform
import random
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "addons" / "shift_rescue")]
from engine import Operation, Problem, Slot, check_plan  # noqa: E402
from engine.baseline import delay_in_place  # noqa: E402
from engine.improve import recover  # noqa: E402
from engine.sample import shift  # noqa: E402

NODES = 60_000
REPEAT = 3


def workload(orders, seed):
    """A 90-minute stop on one of two binders in a shift with little slack."""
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


CASES = (("Notebook case, 6 operations", shift(), (2, 3, 4)),
         ("12 operations", workload(6, 1), (2, 4, 6, 8)),
         ("20 operations", workload(10, 2), (4, 8, 12)),
         ("32 operations", workload(16, 3), (4, 8, 12, 16)))


def main():
    rows = []
    for name, problem, limits in CASES:
        delayed = delay_in_place(problem)
        base = delayed and check_plan(problem, delayed, len(problem.operations))
        rows.append({"case": name, "method": "Delay in place", "limit": None, "status": "policy",
                     "metrics": base, "nodes": 0, "ms": None})
        seeds = []
        for cap in limits:
            times = []
            for _again in range(REPEAT):
                started = time.perf_counter()
                result = recover(problem, cap, NODES, seeds=seeds)
                times.append(1000 * (time.perf_counter() - started))
            if result.plan is not None:
                seeds.append(result.plan)
                assert check_plan(problem, result.plan, cap) == result.metrics
            rows.append({"case": name, "method": "Search", "limit": cap, "status": result.status,
                         "metrics": result.metrics, "nodes": result.nodes,
                         "ms": round(statistics.median(times), 1)})
    model = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text()
                  .splitlines() if line.startswith("model name")), platform.processor())
    report = {"python": platform.python_version(), "cpu": model, "node_limit": NODES,
              "repeat": REPEAT, "rows": rows}
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(report, indent=2) + "\n")
    print(f"Python {report['python']}, {model}, {NODES} nodes per limit, median of {REPEAT}\n")
    print("| Case | Method | Limit | Status | Late orders | Late min | Changes | Nodes | ms |")
    print("| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |")
    for row in rows:
        late, minutes, moves, _drift = row["metrics"] or ("-", "-", "-", "-")
        print(f"| {row['case']} | {row['method']} | {'-' if row['limit'] is None else row['limit']} "
              f"| {row['status']} | {late} | {minutes} | {moves} | {row['nodes']} | "
              f"{'-' if row['ms'] is None else row['ms']} |")


if __name__ == "__main__":
    main()
