"""Real browser journeys against a running, seeded stack."""
from contextlib import contextmanager
import json
import os
import threading
import time

from stack import STATE, Stack, StackError, ensure_demo, say

GROUPS = ("open", "stale")
PICTURES = ("pictures", "late_picture")  # For docs/images, on a new ui database.
STALL_SECONDS = 10


@contextmanager
def stalls():
    """Collect the times in seconds for which the disk of this machine did not answer.

    Other work on a shared machine can freeze every process for longer than a browser
    waits for a page. That says nothing about the page.
    """
    found, done = [], threading.Event()

    def watch():
        path = STATE / "disk-watch"
        while not done.wait(1):
            started = time.monotonic()
            with path.open("w") as file:
                file.write("x")
                file.flush()
                os.fsync(file.fileno())
            if (took := time.monotonic() - started) > STALL_SECONDS:
                found.append(round(took))
        path.unlink(missing_ok=True)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield found
    finally:
        done.set()
        thread.join()


def run_group(stack, shop, group, only=()):
    """Run journeys of one group. Return (completed process, summary)."""
    # Every group gets a draft on orders that no earlier run has moved.
    seed = stack.seed("--incident")
    done = stack.compose(
        "run", "--rm", "--no-deps", "-T", "-e", f"SR_SEED={json.dumps(seed)}",
        "-e", f"SR_DATABASE={stack.database}", "-e", f"SR_SHOP={json.dumps(shop)}", "browser",
        "python3", "tests_browser/run.py", group, *only,
        check=False, capture_output=True, text=True)
    lines = done.stdout.splitlines()
    print("\n".join(line for line in lines if not line.startswith("CHECKS ")))
    found = [line for line in lines if line.startswith("CHECKS ")]
    return done, json.loads(found[-1][7:]) if found else {"names": [], "failed": [group]}


def run_browser(stack, only=()):
    """Run every journey. Raise on the first failing group or when nothing ran."""
    stack.prepare()
    if not (stack.running("odoo") and stack.running("gateway")):
        raise StackError("Start Odoo and the gateway before the browser checks")
    built = stack.compose("build", "browser", check=False, capture_output=True, text=True)
    if built.returncode:
        print((built.stdout + built.stderr)[-3000:])
        raise StackError("The browser image could not be built")
    names, repeated = [], {}
    shop = stack.seed("--shop", "12")
    groups = GROUPS
    if list(only) == ["pictures"]:
        groups, only = PICTURES, ()
    for group in groups:
        with stalls() as frozen:
            done, summary = run_group(stack, shop, group, only)
        ran, failed = summary["names"], summary["failed"]
        if failed and frozen and group not in failed:
            # One more chance, and only for journeys that ran while the machine froze.
            say(f"The disk stood still for {frozen} s. Repeating once: {', '.join(failed)}")
            repeated |= dict.fromkeys(failed, frozen)
            done, summary = run_group(stack, shop, group, failed)
            ran += [name for name in summary["names"] if name not in ran]
            failed = summary["failed"]
        if failed or (done.returncode and not only):
            print(done.stderr[-6000:])
            raise StackError(f"Browser journeys failed: {', '.join(failed) or group}. "
                             f"Screenshots: {stack.out / 'browser'}")
        if not ran and not only:
            raise StackError(f"No browser check ran in group {group}")
        names += ran
    if not names:
        raise StackError("No browser check ran")
    return {"checks": len(names), "names": names, "repeated_after_stall": repeated}


def browser(args):
    """Optional extra words: the stack (default ui), then names of single journeys.

    The word pictures makes the images for the documentation instead.
    """
    mode, *only = args.extra or ["ui"]
    if mode not in ("ui", "test"):
        raise StackError("Use the ui or test stack. The journeys move demo orders")
    stack = Stack(mode)
    ensure_demo(stack)
    stack.up("odoo", "gateway")
    result = run_browser(stack, only)
    say(f"{result['checks']} browser checks passed. Images and recording: {stack.out / 'browser'}")
