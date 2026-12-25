"""Run one group of journeys and print a machine-readable summary."""
import json
import os
import shutil
import sys
import time
import traceback

from playwright.sync_api import sync_playwright

from extended import assumptions, conflict, languages, large, shop, states
from journeys import access, layout, ordering, recovery, stale
from pictures import late, pictures
from support import OUT, Checks

# The second group needs new orders, because the first one moves its own.
GROUPS = {
    "open": (access, ordering, layout, assumptions, states, languages, large, shop, recovery,
             conflict),
    "stale": (stale,),
    # Not part of a normal run: images and the recording for the documentation.
    "pictures": (pictures,),
    "late_picture": (late,),
}


def main():
    seed = json.loads(os.environ["SR_SEED"])
    only = sys.argv[2:]
    os.umask(0)  # The host user must be able to remove what this container writes.
    if sys.argv[1] == next(iter(GROUPS)):
        shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    check, failed = Checks(), []
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        for journey in GROUPS[sys.argv[1]]:
            if only and journey.__name__ not in only:
                continue
            started, done = time.monotonic(), len(check.names)
            try:
                journey(browser, check, seed)
                word = "PASS"
            except Exception:  # Report every journey, then fail the run.
                failed.append(journey.__name__)
                word = "FAIL"
                traceback.print_exc()
                for number, context in enumerate(browser.contexts):
                    for page in context.pages:
                        page.screenshot(path=OUT / f"failed_{journey.__name__}_{number}.png")
            for context in browser.contexts:
                context.close()
            print(f"  {word}  {journey.__name__}: {len(check.names) - done} checks, "
                  f"{time.monotonic() - started:.0f}s", flush=True)
        browser.close()
    print("CHECKS " + json.dumps({"names": check.names, "failed": failed}))
    return 1 if failed or not check.names else 0


if __name__ == "__main__":
    sys.exit(main())
