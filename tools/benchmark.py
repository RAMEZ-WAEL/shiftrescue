"""Compare the search of version 19.0.2.0.0 with the current strategy.

    python3 -B tools/benchmark.py [result.json]                      about a minute
    python3 -B tools/benchmark.py --full result.json --charts DIR    published numbers

Every measurement is one worker process on one CPU with the same wall-clock limit
for both engines. The workloads are synthetic and seeded. Without OR-Tools, named
by SHIFT_RESCUE_SOLVER_PATH, only the search of version 19.0.2.0.0 is measured.
"""
import argparse
import dataclasses
import json
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
import tempfile
import time
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "addons" / "shift_rescue")]
from engine import Operation, Problem, Slot, check_plan  # noqa: E402
from engine.baseline import delay_in_place  # noqa: E402
from engine.codec import plan_from_dict, problem_to_dict  # noqa: E402
from engine.cpsat import available  # noqa: E402
from engine.planner import EXACT_OPERATIONS  # noqa: E402
from engine.sample import shift  # noqa: E402

WORKER = ROOT / "addons" / "shift_rescue" / "engine" / "worker.py"
SOLVER = os.environ.get("SHIFT_RESCUE_SOLVER_PATH")
SHIPPED_NODES = 60_000  # The default of version 19.0.2.0.0 for each limit.
NODES_PER_SECOND = 70_000  # Lets the old search use about the same wall time.
OLD, OLD_LONG, NEW = "2.0 as shipped", "2.0 same time", "Current"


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


def closing_early(orders, seed, stop):
    """The same shop with a longer stop and no time after the last job."""
    p = workload(orders, seed)
    end = max(op.original.end for op in p.operations)
    return dataclasses.replace(p, windows=tuple(Slot(w.center, 0, end) for w in p.windows),
                               blocked=(Slot("Bind A", 60, 60 + stop),))


def plant(count, seed, lines=1):
    """Cutting, binding and packing on stations of different speed, two shifts a day.

    Three stations stop during the first shift. Deadlines leave at most an hour.
    Work that starts in the first 90 minutes is locked unless a stop hits it.
    """
    rng = random.Random(seed)
    pace = {"Cut": (4, 5), "Bind": (4, 5, 6), "Pack": (4, 5)}
    stations = {kind: [(f"{kind} {i + 1}", row[i % len(row)]) for i in range(len(row) * lines)]
                for kind, row in pace.items()}
    free = {center: 0 for row in stations.values() for center, _ in row}
    shifts = [(day * 1440 + start, day * 1440 + end)
              for day in range(14) for start, end in ((0, 480), (510, 990))]

    def place(center, ready, length):
        for start, end in shifts:
            at = max(free[center], ready, start)
            if at + length <= end:
                return Slot(center, at, at + length)
        raise ValueError("The horizon is too short")

    ops, due = [], {}
    while len(ops) < count:
        left = count - len(ops)
        route = ("Cut", "Bind", "Pack") if left == 3 or (left > 4 and rng.random() < 0.5) else (
            "Bind", "Pack") if left > 1 else ("Pack",)
        order, ready, before = f"{len(due):03d}", 0, ()
        for kind in route:
            work = rng.choice((30, 45, 60) if kind == "Bind" else (15, 30))
            # Slower stations take proportionally longer, rounded up to the grid.
            lengths = [(center, -(-work * factor // 60) * 15) for center, factor in stations[kind]]
            slot = min((place(center, ready, length) for center, length in lengths),
                       key=lambda s: (s.end, s.center))
            key = f"{order}-{kind[0]}"
            ops.append(Operation(key, order, slot, tuple(lengths), before))
            before, ready = (key,), slot.end
            free[slot.center] = slot.end + rng.choice((0, 0, 15))
        due[order] = ready + rng.choice((0, 15, 30, 60))
    last = max(free.values())
    days = last // 1440 + 1
    days += days * 1440 - 450 - last < 240
    stops = (Slot("Bind 1", 120, 300), Slot("Cut 1", 90, 210), Slot("Pack 2", 180, 270))
    ops = tuple(dataclasses.replace(op, fixed=op.original.start < 90 and not any(
        gap.center == op.original.center and gap.start < op.original.end for gap in stops))
        for op in ops)
    return Problem(ops, due, tuple(Slot(center, start, end) for center in free
                                   for start, end in shifts[:2 * days]), stops, 15)


@dataclasses.dataclass(frozen=True)
class Case:
    name: str
    problem: Problem
    limits: tuple[int, ...]
    quick: bool = False


def cases():
    return (
        Case("Notebook case", shift(), (1, 2, 3, 4), True),
        Case("One stop", workload(5, 4), (2, 4, 6)),
        Case("One stop", workload(6, 1), (2, 4, 6, 8), True),
        Case("One stop", workload(10, 2), (4, 8, 12), True),
        Case("More work than time", closing_early(10, 2, 180), (12, 20)),
        Case("One stop", workload(16, 3), (4, 8, 12, 16), True),
        Case("Almost no spare time", closing_early(16, 3, 150), (32,)),
        Case("Three stops, two shifts", plant(32, 1), (4, 6, 12)),
        Case("Three stops, two shifts", plant(50, 1), (8, 10, 14, 20), True),
        Case("Three stops, two shifts", plant(100, 1), (12, 16, 24, 36)),
        Case("Three stops, two shifts", plant(250, 1, 2), (12, 20, 30, 50)),
    )


def run_worker(problem, limits, nodes, seconds, solver_path):
    """One measured process. Returns its rows, wall and CPU seconds and peak memory."""
    request = json.dumps({"problem": problem_to_dict(problem), "limits": limits, "nodes": nodes,
                          "seconds": seconds, "solver_path": solver_path})
    cpu = {max(os.sched_getaffinity(0))}
    with tempfile.TemporaryFile("w+") as output, tempfile.TemporaryFile("w+") as errors:
        started = time.perf_counter()
        process = subprocess.Popen(
            [sys.executable, "-I", "-B", str(WORKER)], stdin=subprocess.PIPE, stdout=output,
            stderr=errors, text=True, preexec_fn=lambda: os.sched_setaffinity(0, cpu))
        process.stdin.write(request)
        process.stdin.close()
        _, status, usage = os.wait4(process.pid, 0)
        wall = time.perf_counter() - started
        process.returncode = os.waitstatus_to_exitcode(status)
        output.seek(0)
        rows = [json.loads(line) for line in output]
        if process.returncode or len(rows) != len(limits):
            errors.seek(0)
            raise RuntimeError(f"Worker exit {process.returncode}: {errors.read()[-2000:]}")
    for row in rows:
        if row["plan"] is not None:
            metrics = check_plan(problem, plan_from_dict(row["plan"]), row["limit"])
            assert list(metrics) == row["metrics"], "The worker reported different metrics"
    return rows, wall, usage.ru_utime + usage.ru_stime, usage.ru_maxrss / 1024


def measure(case, method, seconds, repeat):
    """Median of repeated runs, or a refusal when the engine rejects the size."""
    size = len(case.problem.operations)
    common = {"case": case.name, "operations": size, "method": method}
    if method != NEW and size > EXACT_OPERATIONS:
        return [{**common, "limit": limit, "status": "refused", "metrics": None, "bounds": None}
                for limit in case.limits], None
    nodes = SHIPPED_NODES if method != OLD_LONG else int(
        NODES_PER_SECOND * seconds / len(case.limits))
    runs = [run_worker(case.problem, case.limits, nodes, seconds, SOLVER if method == NEW else None)
            for _again in range(repeat)]
    rows = []
    for index, limit in enumerate(case.limits):
        same = [run[0][index] for run in runs]
        first = same[0]
        rows.append({
            **common, "limit": limit, "status": first["status"], "metrics": first["metrics"],
            "bounds": first["bounds"], "engine": first["engine"], "nodes": first["nodes"],
            "reproducible": all(row["reproducible"] for row in same),
            "identical": len({json.dumps([row["status"], row["metrics"], row["plan"]])
                              for row in same}) == 1,
            "ms": round(statistics.median(row["elapsed_ms"] for row in same), 1)})
    process = {**common, "limits": list(case.limits), "nodes_per_limit": nodes, "runs": repeat,
               "wall_s": round(statistics.median(run[1] for run in runs), 2),
               "cpu_s": round(statistics.median(run[2] for run in runs), 2),
               "peak_mb": round(max(run[3] for run in runs)),
               "each_run": [{"wall_s": round(run[1], 2), "cpu_s": round(run[2], 2),
                             "reproducible": all(row["reproducible"] for row in run[0])}
                            for run in runs]}
    return rows, process


def sweep(seconds, seeds):
    """One limit on many seeds, so that single instances do not decide the picture."""
    result = []
    for name, build, sizes in (("One stop", lambda n, s: workload(n // 2, s), (12, 20, 32)),
                               ("Three stops, two shifts", plant, (32,))):
        for size in sizes:
            for seed in seeds:
                case = Case(name, build(size, seed), (size * 3 // 8,))
                row = {"case": name, "operations": size, "seed": seed, "limit": case.limits[0]}
                for method in (OLD_LONG, NEW):
                    answer = measure(case, method, seconds, 1)[0][0]
                    row[method] = {key: answer[key] for key in ("status", "metrics", "ms")}
                result.append(row)
                print(f"  sweep {size:>3} seed {seed}: {row[OLD_LONG]['status']} "
                      f"{row[OLD_LONG]['metrics']} | {row[NEW]['status']} {row[NEW]['metrics']}",
                      file=sys.stderr, flush=True)
    return result


def outcome(old, new):
    """How the current answer compares with the old one for the same question."""
    def rank(row):
        return tuple(row["metrics"]) if row["metrics"] else (float("inf"),)

    if rank(new) != rank(old):
        return "better plan" if rank(new) < rank(old) else "worse plan"
    proven = [row["status"] in ("optimal", "infeasible") for row in (old, new)]
    return "same" if proven[0] == proven[1] else "proof added" if proven[1] else "proof lost"


def machine():
    model = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text()
                  .splitlines() if line.startswith("model name")), platform.processor())
    version = None
    if available(SOLVER):
        found = sorted(Path(SOLVER).glob("ortools-*.dist-info"))
        version = found[0].name.removeprefix("ortools-").removesuffix(".dist-info") if found else "?"
    return {"python": platform.python_version(), "cpu": model, "ortools": version,
            "system": f"{platform.system()} {platform.machine()}"}


def table(report):
    lines = ["| Operations | Case | Limit | Engine | Status | Late orders | Late min | Changes "
             "| Start shift | Proven lower bound | ms |",
             "| ---: | --- | ---: | --- | --- | ---: | ---: | ---: | ---: | --- | ---: |"]
    for row in report["rows"]:
        late, minutes, moves, drift = row["metrics"] or ("-",) * 4
        bounds = "{} / {}".format(*row["bounds"]) if row["bounds"] else "-"
        lines.append(
            f"| {row['operations']} | {row['case']} | {row['limit'] or '-'} | {row['method']} "
            f"| {row['status']} | {late} | {minutes} | {moves} | {drift} | {bounds} "
            f"| {row.get('ms', '-')} |")
    return "\n".join(lines)


# -- charts -----------------------------------------------------------------------
# Plain SVG on an opaque light card, so GitHub shows it alike in both themes. Every
# bar carries its value as text, and the engines differ in pattern as well as color.
STYLE = """
  text { font: 13px system-ui, -apple-system, "Segoe UI", sans-serif; fill: #1f2328 }
  .title { font-size: 17px; font-weight: 600 } .note { fill: #57606a; font-size: 12px }
  .old { fill: url(#stripes); stroke: #9a4a00 } .new { fill: #0b5cad; stroke: #0b5cad }
"""
WIDTH, LEFT, SPAN = 960, 370, 270


def svg(title, description, legend, groups, scale):
    """Horizontal bars. ``groups`` holds (label, [(class, value or None, text), ...])."""
    top, parts = 104, []
    y = top
    for label, bars in groups:
        middle = y + 11 * len(bars) + 4
        parts.append(f'<text x="{LEFT - 12}" y="{middle}" text-anchor="end">{escape(label)}</text>')
        for kind, value, text in bars:
            width = 0 if value is None else max(1.5, SPAN * scale(value))
            if width:
                parts.append(f'<rect class="{kind}" x="{LEFT}" y="{y}" width="{width:.1f}" '
                             'height="16" rx="2"/>')
            parts.append(f'<text x="{LEFT + width + 8:.1f}" y="{y + 13}">{escape(text)}</text>')
            y += 22
        y += 12
    keys = "".join(
        f'<rect class="{kind}" x="{24 + 330 * index}" y="66" width="18" height="14" rx="2"/>'
        f'<text x="{50 + 330 * index}" y="78">{escape(text)}</text>'
        for index, (kind, text) in enumerate(legend))
    height = y + 16
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" \
viewBox="0 0 {WIDTH} {height}" role="img" aria-labelledby="t d">
<title id="t">{escape(title)}</title>
<desc id="d">{escape(description)}</desc>
<style>{STYLE}</style>
<defs><pattern id="stripes" width="6" height="6" patternUnits="userSpaceOnUse" \
patternTransform="rotate(45)"><rect width="6" height="6" fill="#ffe3c7"/>\
<rect width="2.5" height="6" fill="#c46210"/></pattern></defs>
<rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{height - 1}" rx="8" fill="#ffffff" stroke="#d0d7de"/>
<text class="title" x="24" y="32">{escape(title)}</text>
<text class="note" x="24" y="52">{escape(description)}</text>
{keys}
{chr(10).join(parts)}
</svg>
"""


STATUS = {"optimal": "proven best", "feasible": "not proven", "infeasible": "proven impossible",
          "unknown": "no answer", "refused": "size not accepted"}


def write_charts(report, directory):
    rows, answers = [row for row in report["rows"] if row["limit"] is not None], {}
    for row in rows:
        answers.setdefault((row["operations"], row["case"], row["limit"]), {})[row["method"]] = row
    legend = [("old", "Search of 19.0.2.0.0, same time"), ("new", "Current strategy")]

    def quality(row):
        if not row["metrics"]:
            return None, STATUS[row["status"]]
        late, minutes, moves, _ = row["metrics"]
        return minutes, f"{minutes} min, {late} late, {moves} changed, {STATUS[row['status']]}"

    groups = [(f"{size} operations, {name[0].lower()}{name[1:]}, limit {limit}", [
        ("old", *quality(found[OLD_LONG])), ("new", *quality(found[NEW]))])
        for (size, name, limit), found in answers.items()
        if 10 <= size <= EXACT_OPERATIONS and NEW in found
        and not found[OLD_LONG]["status"] == found[NEW]["status"] == "infeasible"]
    longest = max((value for _, bars in groups for _, value, _ in bars if value), default=1)
    (directory / "benchmark-quality.svg").write_text(svg(
        "Late minutes by change limit", "Shorter is better. Late orders rank before late minutes.",
        legend, groups, lambda value: value / longest))

    def effort(process, found):
        settled = sum(row["status"] in ("optimal", "infeasible") for row in found)
        return process["wall_s"], f"{process['wall_s']} s, {settled} of {len(found)} limits proven"

    groups = []
    for process in report["processes"]:
        if process["method"] != NEW:
            continue
        size, name = process["operations"], process["case"]
        bars = []
        for kind, method in (("old", OLD_LONG), ("new", NEW)):
            found = [row for row in rows if (row["operations"], row["case"], row["method"])
                     == (size, name, method)]
            match = [other for other in report["processes"] if (
                other["operations"], other["case"], other["method"]) == (size, name, method)]
            bars.append((kind, *effort(match[0], found)) if match
                        else (kind, None, STATUS["refused"]))
        groups.append((f"{size} operations, {name[0].lower()}{name[1:]}", bars))
    (directory / "benchmark-time.svg").write_text(svg(
        "Time and proofs by size",
        f"Wall time of the whole process on one CPU. The limit is {report['seconds']} s for all "
        "change limits together.", legend, groups, lambda value: value / (report["seconds"] * 1.1)))


def effort_table(report):
    lines = ["| Operations | Case | Engine | Wall s | Slowest run s | CPU s | Peak MB |",
             "| ---: | --- | --- | ---: | ---: | ---: | ---: |"]
    for row in report["processes"]:
        slowest = max(run["wall_s"] for run in row["each_run"])
        lines.append(f"| {row['operations']} | {row['case']} | {row['method']} | {row['wall_s']} "
                     f"| {slowest} | {row['cpu_s']} | {row['peak_mb']} |")
    return "\n".join(lines)


def spread(count, repeat=2):
    """Requests as Odoo sends them: limits spread over all operations of a case."""
    report = {**machine(), "mode": f"{count} limits", "repeat": repeat,
              "load_before": os.getloadavg(), "runs": []}
    print("| Operations | Limit s | Wall s | CPU s | Repeatable | Same plans | Proven limits |\n"
          "| ---: | ---: | ---: | ---: | --- | --- | ---: |")
    for case in cases():
        size = len(case.problem.operations)
        if case.name != "Three stops, two shifts":
            continue
        limits = tuple(round(index * size / (count - 1)) for index in range(count))
        for seconds in (20, 60) if size >= 100 else (20,):
            rows, process = measure(dataclasses.replace(case, limits=limits), NEW, seconds, repeat)
            report["runs"].append({"seconds": seconds, "process": process, "rows": rows})
            proven = sum(row["status"] in ("optimal", "infeasible") for row in rows)
            print(f"| {size} | {seconds} | {process['wall_s']} | {process['cpu_s']} "
                  f"| {'yes' if all(row['reproducible'] for row in rows) else 'no'} "
                  f"| {'yes' if all(row['identical'] for row in rows) else 'no'} "
                  f"| {proven} of {count} |", flush=True)
    report["load_after"] = os.getloadavg()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", nargs="?", type=Path)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--charts", type=Path, metavar="DIR")
    parser.add_argument("--spread", type=int, metavar="COUNT",
                        help="only measure requests with this many change limits. Odoo sends up to "
                             "13, above 50 operations 5")
    options = parser.parse_args()
    if options.spread:
        if not available(SOLVER):
            parser.error("OR-Tools is not available here")
        report = spread(options.spread)
        if options.output:
            options.output.write_text(json.dumps(report, indent=1) + "\n")
        return
    seconds, repeat = (20, 3) if options.full else (4, 1)
    methods = [OLD, OLD_LONG] if options.full else [OLD_LONG]
    if available(SOLVER):
        methods.append(NEW)
    else:
        print("OR-Tools is not available here. Only the search of 19.0.2.0.0 is measured.\n")
    report = {**machine(), "mode": "full" if options.full else "quick", "seconds": seconds,
              "repeat": repeat, "load_before": os.getloadavg(), "rows": [], "processes": []}
    for case in cases():
        if not (options.full or case.quick):
            continue
        plan = delay_in_place(case.problem)
        size = len(case.problem.operations)
        report["rows"].append({
            "case": case.name, "operations": size, "method": "Delay in place", "limit": None,
            "status": "policy" if plan else "no plan", "bounds": None,
            "metrics": plan and check_plan(case.problem, plan, size)})
        for method in methods:
            rows, process = measure(case, method, seconds, repeat)
            report["rows"] += rows
            if process:
                report["processes"].append(process)
                print(f"  {size:>3} operations, {method}: {process['wall_s']} s", file=sys.stderr,
                      flush=True)
    if options.full and NEW in methods:
        report["sweep_seconds"] = 10
        report["sweep"] = sweep(10, range(100, 108))
    report["load_after"] = os.getloadavg()
    if options.output:
        options.output.write_text(json.dumps(report, indent=1) + "\n")
    if options.charts:
        write_charts(report, options.charts)
    print(f"Python {report['python']}, OR-Tools {report['ortools']}, {report['cpu']}, one CPU, "
          f"{seconds} s for all limits of a case, median of {repeat}\n")
    print(table(report))
    print(f"\nWhole process, median of {repeat}. Peak memory is the largest run.\n")
    print(effort_table(report))
    print("\nLoad average over 1, 5 and 15 minutes: {:.1f}, {:.1f}, {:.1f} before and "
          "{:.1f}, {:.1f}, {:.1f} after.".format(*report["load_before"], *report["load_after"]))
    if "sweep" in report:
        counts = {}
        for row in report["sweep"]:
            key = row["case"], row["operations"]
            word = outcome(row[OLD_LONG], row[NEW])
            counts.setdefault(key, {}).setdefault(word, []).append(row["seed"])
        print("\n| Sweep, 8 seeds each | Operations | Current against 2.0 with the same time |\n"
              "| --- | ---: | --- |")
        for (name, size), found in counts.items():
            print(f"| {name} | {size} | " + ", ".join(
                f"{len(seeds)} {word}" for word, seeds in sorted(found.items())) + " |")


if __name__ == "__main__":
    main()
