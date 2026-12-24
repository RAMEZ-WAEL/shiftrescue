"""Real browser journeys against a running, seeded stack."""
import json

from stack import Stack, StackError, ensure_demo, say

GROUPS = ("open", "stale")


def run_browser(stack, only=()):
    """Run every journey. Raise on the first failing group or when nothing ran."""
    stack.prepare()
    if not (stack.running("odoo") and stack.running("gateway")):
        raise StackError("Start Odoo and the gateway before the browser checks")
    built = stack.compose("build", "browser", check=False, capture_output=True, text=True)
    if built.returncode:
        print((built.stdout + built.stderr)[-3000:])
        raise StackError("The browser image could not be built")
    names = []
    for group in GROUPS:
        # Every group gets a draft on orders that no earlier run has moved.
        seed = stack.seed("--incident")
        done = stack.compose(
            "run", "--rm", "--no-deps", "-T", "-e", f"SR_SEED={json.dumps(seed)}",
            "-e", f"SR_DATABASE={stack.database}", "browser",
            "python3", "tests_browser/run.py", group, *only,
            check=False, capture_output=True, text=True)
        lines = done.stdout.splitlines()
        print("\n".join(line for line in lines if not line.startswith("CHECKS ")))
        found = [line for line in lines if line.startswith("CHECKS ")]
        summary = json.loads(found[-1][7:]) if found else {"names": [], "failed": [group]}
        ran = summary["names"]
        if summary["failed"] or (done.returncode and not only):
            print(done.stderr[-6000:])
            raise StackError(f"Browser journeys failed: {', '.join(summary['failed']) or group}. "
                             f"Screenshots: {stack.out / 'browser'}")
        if not ran and not only:
            raise StackError(f"No browser check ran in group {group}")
        names += ran
    if not names:
        raise StackError("No browser check ran")
    return {"checks": len(names), "names": names}


def browser(args):
    """Optional extra words: the stack (default ui), then names of single journeys."""
    mode, *only = args.extra or ["ui"]
    if mode not in ("ui", "test"):
        raise StackError("Use the ui or test stack. The journeys move demo orders")
    stack = Stack(mode)
    ensure_demo(stack)
    stack.up("odoo", "gateway")
    result = run_browser(stack, only)
    say(f"{result['checks']} browser checks passed. Images and recording: {stack.out / 'browser'}")
