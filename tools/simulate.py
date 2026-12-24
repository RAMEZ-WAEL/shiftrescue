"""Generate the offline browser demo from the Python planner's actual results."""
import dataclasses
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "addons" / "shift_rescue"))
from engine import solve
from engine.sample import shift


def run():
    dataset = {}
    for outage in (0, 30, 60, 90, 120):
        for frozen in (0, 1):
            p = shift(outage)
            if frozen:
                p = dataclasses.replace(p, operations=tuple(
                    dataclasses.replace(o, fixed=True) if o.order == "103" else o
                    for o in p.operations))
            for cap in (1, 2, 3, 4):
                result = solve(p, cap)
                dataset[f"{outage}-{frozen}-{cap}"] = dataclasses.asdict(result)
                if (outage, frozen) == (90, 0):
                    print(f"cap={cap}   {result.status:<12}  {result.metrics}   {result.nodes} nodes")
    payload = {"runs": dataset, "base": dataclasses.asdict(shift(0))}
    template = (root / "tools" / "preview.template").read_text(encoding="utf8")
    output = root / "examples" / "ShiftRescue.html"
    output.parent.mkdir(exist_ok=True)
    output.write_text(template.replace("__DATA__", json.dumps(payload, separators=(",", ":")).replace(
        "<", r"\u003c")), encoding="utf8")
    print(f"Saved {len(dataset)} scenarios to {output}")


if __name__ == "__main__":
    run()
