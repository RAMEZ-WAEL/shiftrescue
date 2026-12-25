"""Solve one snapshot in a separate, resource-limited process.

Reads a JSON request on standard input. Writes one JSON line per change limit,
so a caller that has to kill this process keeps the limits already finished.
With ``progress`` in the request, better plans of unfinished limits are written
too. The last line for a limit counts.

Request: ``problem``, ``limits``, ``nodes``, ``seconds``, optional ``seeds``,
``solver_path`` (the OR-Tools directory, "" when it is on the normal path, left
out or null to do without it) and ``memory_mb``.
"""
import json
import os
from pathlib import Path
import resource
import sys

MAX_SECONDS = 120
MEMORY_MB = 512
MEMORY_MB_WITH_CPSAT = 2048  # Address space. OR-Tools maps far more than it uses.


def main():
    request = json.loads(sys.stdin.read())
    seconds = min(float(request["seconds"]), MAX_SECONDS)
    solver_path = request.get("solver_path")
    # The search uses one thread, so CPU time cannot exceed wall time.
    resource.setrlimit(resource.RLIMIT_CPU, (int(seconds) + 3, int(seconds) + 4))
    memory = 1024 * 1024 * int(request.get("memory_mb") or (
        MEMORY_MB if solver_path is None else MEMORY_MB_WITH_CPSAT))
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
        os.environ[name] = "1"  # NumPy would otherwise start one thread per core.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from engine.codec import plan_from_dict, plan_to_dict, problem_from_dict
    from engine.strategy import compare

    def write(row):
        print(json.dumps({
            "limit": row.limit, "status": row.status, "metrics": row.metrics, "nodes": row.nodes,
            "elapsed_ms": row.elapsed_ms, "engine": row.engine, "bounds": row.bounds,
            "reproducible": row.reproducible,
            "plan": None if row.plan is None else plan_to_dict(row.plan),
        }), flush=True)

    for row in compare(
            problem_from_dict(request["problem"]), request["limits"], request["nodes"], seconds,
            [plan_from_dict(plan) for plan in request.get("seeds") or []], solver_path,
            progress=write if request.get("progress") else None):
        write(row)


if __name__ == "__main__":
    main()
