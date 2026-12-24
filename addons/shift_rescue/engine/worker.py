"""Solve one snapshot in a separate, resource-limited process.

Reads a JSON request on standard input. Writes one JSON line per change limit,
so a caller that has to kill this process keeps the limits already finished.
"""
import json
from pathlib import Path
import resource
import sys
import time


def main():
    request = json.loads(sys.stdin.read())
    seconds = float(request["seconds"])
    resource.setrlimit(resource.RLIMIT_CPU, (int(seconds) + 2, int(seconds) + 3))
    memory = 512 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from engine.codec import plan_from_dict, plan_to_dict, problem_from_dict
    from engine.improve import recover

    problem = problem_from_dict(request["problem"])
    limits = request["limits"]
    finish = time.monotonic() + seconds
    seeds = [plan_from_dict(plan) for plan in request.get("seeds", [])]
    for index, cap in enumerate(limits):
        started = time.monotonic()
        # Unused time flows to the remaining, usually harder, limits.
        share = started + max(0.0, finish - started) / (len(limits) - index)
        result = recover(problem, cap, request["nodes"],
                         lambda share=share: time.monotonic() >= share, seeds)
        if result.plan is not None:
            seeds.append(result.plan)
        print(json.dumps({
            "limit": cap, "status": result.status, "metrics": result.metrics,
            "nodes": result.nodes, "elapsed_ms": round(1000 * (time.monotonic() - started), 1),
            "plan": None if result.plan is None else plan_to_dict(result.plan),
        }), flush=True)


if __name__ == "__main__":
    main()
