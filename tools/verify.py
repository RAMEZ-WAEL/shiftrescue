"""Checks behind make lint, unit, test, verify, benchmark, package and rehearse.

A check passes only when the expected tests were discovered and executed. The
isolated test stack only holds disposable databases.
"""
import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import zipfile

from stack import (ADDON, CPUS, CPUSET, JOBS, ROOT, STATE, Stack, StackError, addon_digest,
                   say)

TEMPLATE = "shiftrescue_template"
PREVIOUS = "19.0.2.0.0"
CPU_FLAGS = ["--cpuset-cpus", CPUSET] if CPUSET else []
RUFF = ("ghcr.io/astral-sh/ruff:0.17.8@sha256:"
        "49a800f3cfca89f992186078528dc5b8d331c25256b215b598dabcaa982f98fb")
ACTIONLINT = ("rhysd/actionlint:1.7.7@sha256:"
              "887a259a5a534f3c4f36cb02dca341673c6089431057242cdc931e9f133147e9")


def native_suites():
    """Map each test file to its classes and test count, read from the source.

    A missing import or a renamed class then shows up as a count mismatch.
    """
    suites = {}
    for path in sorted((ROOT / "addons" / ADDON / "tests").glob("test_*.py")):
        classes = [node for node in ast.parse(path.read_text()).body
                   if isinstance(node, ast.ClassDef)]
        counts = {node.name: sum(isinstance(item, ast.FunctionDef) and item.name.startswith("test_")
                                 for item in node.body) for node in classes}
        suites[path.stem] = {name: count for name, count in counts.items() if count}
    return {name: classes for name, classes in suites.items() if classes}


def prepare_template(stack):
    """Install once. Every suite then works on its own copy of this database."""
    stack.prepare()
    stack.build("odoo", "task")
    stack.up("db")
    marker = stack.dir / "template.sha256"
    # Client files and test files do not change the installed database.
    digest = addon_digest(skip=("static", "tests"))
    if marker.exists() and marker.read_text() == digest and stack.database_ready(TEMPLATE):
        return
    marker.unlink(missing_ok=True)
    stack.drop_database(TEMPLATE)
    say("Installing the addon in a new test database without demo data")
    stack.odoo("-i", ADDON, database=TEMPLATE, log="install.log")
    marker.write_text(digest)


def copy_database(stack, name):
    stack.drop_database(name)
    stack.psql(f'CREATE DATABASE "{name}" TEMPLATE "{TEMPLATE}"')


def copy_files(stack, name):
    """A web session also needs the attachments of the copied database."""
    code, output = stack.task("sh", "-c", f"cd /var/lib/odoo/filestore && rm -rf {name} && "
                              f"cp -r {TEMPLATE} {name}")
    if code:
        raise StackError(f"Could not copy the filestore: {output[-300:]}")


def native_suite(stack, name, classes):
    """Run one test file. Reject failures, skips and a wrong number of tests."""
    database = f"shiftrescue_{name}"
    copy_database(stack, database)
    tags = ",".join(f"/{ADDON}:{cls}" for cls in classes)
    code, output = stack.task(
        "odoo", "-d", database, "--no-http", "--stop-after-init", "--max-cron-threads=0",
        "--test-tags", tags, log=f"{name}.log")
    stack.drop_database(database)
    found = re.search(r"(\d+) failed, (\d+) error\(s\) of (\d+) tests", output)
    if not found:
        return {"suite": name, "ok": False, "why": "no test summary", "ran": 0, "log": f"{name}.log"}
    failed, errors, ran = map(int, found.groups())
    skipped = len(re.findall(r"\bskipped\b", output))
    expected = sum(classes.values())
    why = []
    if code or failed or errors:
        why.append(f"exit {code}, {failed} failed, {errors} errors")
    if ran != expected:
        why.append(f"{ran} tests ran, {expected} expected")
    if skipped:
        why.append(f"{skipped} skipped")
    return {"suite": name, "ok": not why, "why": "; ".join(why), "ran": ran, "skipped": skipped,
            "log": f"{name}.log"}


def run_native(stack, only=(), extra=()):
    """Run test files, up to JOBS at a time, each on its own database copy.

    ``extra`` are further independent checks that share the worker pool.
    """
    prepare_template(stack)
    suites = {name: classes for name, classes in native_suites().items()
              if not only or name in only}
    if not suites:
        raise StackError("No native tests were discovered")
    with ThreadPoolExecutor(JOBS) as pool:
        others = [pool.submit(check, stack) for check in extra]
        rows = list(pool.map(lambda item: native_suite(stack, *item), suites.items()))
    for row in rows:
        print(f"  {'PASS' if row['ok'] else 'FAIL'}  {row['suite']}: {row['ran']} tests"
              + (f" ({row['why']}, see {stack.dir / row['log']})" if row["why"] else ""))
    results = [other.result() for other in others]
    if not all(row["ok"] for row in rows):
        raise StackError("Native Odoo tests failed")
    native = {"tests": sum(row["ran"] for row in rows),
              "suites": {row["suite"]: row["ran"] for row in rows}}
    return [native, *results]


def unittest_summary(output, label):
    """Return the number of tests that ran, or fail on errors, skips and zero."""
    found = re.search(r"^Ran (\d+) tests? in", output, re.M)
    last = output.strip().splitlines()[-1] if output.strip() else ""
    if not found or not int(found[1]) or last != "OK":
        print(output[-6000:])
        raise StackError(f"{label} failed, was skipped or ran no test")
    return int(found[1])


def run_transactions(stack):
    prepare_template(stack)
    copy_database(stack, "shiftrescue_transactions")
    code, output = stack.task("python3", "/mnt/tools/transactions.py", "--database",
                              "shiftrescue_transactions", log="transactions.log")
    ran = unittest_summary(output, "Transaction tests")
    if code:
        raise StackError(f"Transaction tests exited with {code}")
    stack.drop_database("shiftrescue_transactions")
    print(f"  PASS  transactions: {ran} tests on independent connections")
    return {"tests": ran}


def run_lifecycle(stack):
    """S01 on a copy of the clean install: seed twice, use, update."""
    database = "shiftrescue_lifecycle"
    prepare_template(stack)
    copy_database(stack, database)

    def state(*flags):
        output = stack.script("lifecycle.py", *flags, database=database, log="lifecycle.log")
        return json.loads(re.search(r"^STATE (.*)$", output, re.M)[1])

    clean = state()
    if clean["modules_with_demo_data"] or clean["records"]["mrp.production"][0]:
        raise StackError("The clean installation contains demo data")
    first = stack.seed(database=database)
    after_first = state()
    second = stack.seed(database=database)
    after_second = state()
    if not first["created"] or second["created"] or after_first != after_second:
        raise StackError("Seeding twice changed the database")
    if [after_first["records"][m][0] for m in ("mrp.production", "mrp.workorder")] != [3, 6]:
        raise StackError("The demo does not hold three orders and six work orders")
    used = state("--exercise")
    stack.odoo("-u", ADDON, database=database, log="lifecycle_update.log")
    if state() != used:
        raise StackError("The module update changed stored records")
    third = stack.seed(database=database)
    if third["created"] or state() != used:
        raise StackError("Seeding after use changed the applied demo")
    stack.script("uninstall.py", database=database, log="uninstall.log")
    stack.drop_database(database)
    print("  PASS  lifecycle: clean install, seed twice, recovery, update, records kept, uninstall")
    return {"records": {k: v[0] for k, v in used["records"].items()}, "version": used["version"]}


def previous_release():
    """The addon and tools of the last release, from its archive."""
    target = STATE / "previous"
    shutil.rmtree(target, ignore_errors=True)
    archive = ROOT / "releases" / PREVIOUS / f"shiftrescue-{PREVIOUS}.zip"
    if not archive.exists():
        raise StackError(f"The archive of release {PREVIOUS} is needed: {archive.relative_to(ROOT)}")
    with zipfile.ZipFile(archive) as handle:
        handle.extractall(target)
    return target / "shiftrescue"


def run_upgrade(stack):
    """Install the previous release, use it, then update it to this one."""
    stack = Stack(stack.mode)  # Its extra mounts must not reach checks that run beside it.
    old = previous_release()
    database = "shiftrescue_upgrade"
    stack.prepare()
    stack.build("odoo", "task")
    stack.up("db")
    stack.drop_database(database)

    def state(output):
        return json.loads(re.search(r"^STATE (.*)$", output, re.M)[1])

    stack.mounts = [f"{old / 'addons'}:/mnt/extra-addons:ro", f"{old / 'tools'}:/mnt/tools:ro"]
    try:
        stack.odoo("-i", ADDON, database=database, log="upgrade_install.log")
        stack.seed(database=database)
        before = state(stack.script("lifecycle.py", "--exercise", database=database,
                                    log="upgrade.log"))
    finally:
        stack.mounts = []
    if before["version"] != PREVIOUS:
        raise StackError(f"Expected {PREVIOUS}, found {before['version']}")
    stack.odoo("-u", ADDON, database=database, log="upgrade_update.log")
    after = state(stack.script("lifecycle.py", database=database, log="upgrade.log"))
    if after["records"] != before["records"] or after["version"] == PREVIOUS:
        raise StackError("The upgrade changed stored records")
    if "UPGRADED OK" not in stack.script("upgraded.py", database=database, log="upgrade.log"):
        raise StackError("The upgraded database does not work")
    stack.drop_database(database)
    shutil.rmtree(old.parent)
    print(f"  PASS  upgrade: {PREVIOUS} to {after['version']}, records kept, old plan readable, "
          "new plan applied")
    return {"from": PREVIOUS, "to": after["version"],
            "records": sum(row[0] for row in after["records"].values())}


# Highest number of queries for any size. More means a query per record came back.
QUERY_LIMITS = {"snapshot": 60, "request comparison": 80, "background search": 20,
                "open workspace": 40, "approve": 70, "apply": 220}


def run_scale(stack, orders=(8, 25, 62), seconds=60, limit=24):
    """Queries and time of the Odoo side for growing scenarios."""
    prepare_template(stack)
    copy_database(stack, "shiftrescue_scale")
    output = stack.script("scale.py", "--limit", str(limit), "--seconds", str(seconds), "--orders",
                          *map(str, orders), database="shiftrescue_scale", log="scale.log")
    rows = [json.loads(line[6:]) for line in output.splitlines() if line.startswith("SCALE ")]
    failed = [row for row in rows if "error" in row]
    if failed or len(rows) != len(orders):
        raise StackError(f"The scale check failed: {failed or 'no result'}")
    stack.drop_database("shiftrescue_scale")
    for row in rows:
        for step, most in QUERY_LIMITS.items():
            if row[step]["queries"] > most:
                raise StackError(f"{step} took {row[step]['queries']} queries for "
                                 f"{row['operations']} operations, {most} allowed")
        if row["apply"]["status"] != "applied":
            raise StackError(f"The plan for {row['operations']} operations was not applied")
    print(f"  PASS  scale: {', '.join(str(row['operations']) for row in rows)} operations "
          "compared, approved and applied within the query limits")
    return rows


def run_web(stack):
    """S09 on a seeded server, then the restart part of S01 on the same records."""
    from browser import run_browser
    copy_database(stack, stack.database)
    copy_files(stack, stack.database)
    stack.seed()
    stack.up("odoo", "gateway")
    result = run_browser(stack)
    if not result.get("checks"):
        raise StackError("No browser check ran")
    print(f"  PASS  browser: {result['checks']} checks")

    def state():
        output = stack.script("lifecycle.py", log="restart.log")
        return re.search(r"^STATE (.*)$", output, re.M)[1]

    stack.compose("stop", "gateway", "odoo", capture_output=True)
    before = state()
    stack.compose("restart", "db", capture_output=True)
    stack.up("odoo", "gateway")
    if state() != before:
        raise StackError("A restart changed stored records")
    print("  PASS  restart: database and server restarted, records kept")
    stack.compose("stop", "gateway", "odoo", capture_output=True)
    return result


def unpinned_references():
    """Images need a digest, actions a full commit and Python packages a hash."""
    found = []
    rules = [("compose.yaml", r"\s*image: (?!\*)", "@sha256:"),
             (".github/workflows/ci.yml", r"\s*(- )?uses: ", r"@[0-9a-f]{40}\b")]
    rules += [(str(path.relative_to(ROOT)), r"FROM ", "@sha256:")
              for path in sorted((ROOT / "docker").glob("*.Dockerfile"))]
    rules += [(str(path.relative_to(ROOT)), r"[a-z].*==", r"\\$")
              for path in sorted((ROOT / "docker" / "requirements").glob("*.txt"))]
    for name, line_rule, pin in rules:
        lines = [line for line in (ROOT / name).read_text().splitlines() if re.match(line_rule, line)]
        if not lines:
            found.append(f"{name} has nothing to check")
        found += [f"{name}: {line.strip()}" for line in lines if not re.search(pin, line)]
    return found


def run_lint():
    mount = ["docker", "run", "--rm", "--network", "none", *CPU_FLAGS, "--user",
             f"{os.getuid()}:{os.getgid()}", "-v", f"{ROOT}:/src:ro", "-w", "/src"]
    for name, command in (("ruff", [*mount, RUFF, "check", "--no-cache", "."]),
                          ("actionlint", [*mount, ACTIONLINT, "-no-color",
                                          ".github/workflows/ci.yml"])):
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode:
            print(done.stdout[-6000:], done.stderr[-2000:])
            raise StackError(f"{name} reported problems")
    unpinned = unpinned_references()
    if unpinned:
        raise StackError(f"Unpinned references: {unpinned}")
    print("  PASS  lint: ruff, actionlint, images, actions and packages pinned")


def in_image(stack, *command, memory="3g", cpus=4):
    """Run a command without network in the Odoo image, which holds the solver."""
    cpus = str(min(cpus, len(CPUS)))  # Docker refuses more than the machine has.
    return subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--memory", memory, "--cpus", cpus,
         *CPU_FLAGS,
         "--cap-drop", "ALL", "--user", f"{os.getuid()}:{os.getgid()}",
         "-v", f"{ROOT}:/src:ro", "-w", "/src",
         "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python3", f"{stack.project}-odoo",
         "-B", *command], capture_output=True, text=True)


def run_unit():
    stack = Stack("test")
    stack.prepare()
    stack.build("odoo")
    done = in_image(stack, "-m", "unittest", "discover", "-s", "tests")
    ran = unittest_summary(done.stderr, "Reference tests")
    demo = ROOT / "examples" / "ShiftRescue.html"
    before = demo.read_bytes()
    subprocess.run([sys.executable, "-B", "tools/simulate.py"], cwd=ROOT, check=True,
                   capture_output=True)
    if demo.read_bytes() != before:
        raise StackError("The offline demo was not generated from the current engine")
    print(f"  PASS  unit: {ran} tests, offline demo matches the engine")
    return {"tests": ran}


def run_offline_demo(stack):
    stack.compose("build", "-q", "browser", capture_output=True)
    done = stack.compose("run", "--rm", "--no-deps", "-T", "browser", "python3",
                         "tools/test_browser.py", check=False, capture_output=True, text=True)
    if done.returncode or "PASS, 40 scenarios" not in done.stdout:
        print(done.stdout[-3000:], done.stderr[-3000:])
        raise StackError("The offline demo check failed")
    print("  PASS  offline demo: 40 scenarios at two widths")


def run_benchmark(*options):
    """A short comparison with the previous engine. ``--full`` repeats the published one."""
    stack = Stack("test")
    stack.prepare()
    stack.build("odoo")
    done = in_image(stack, "tools/benchmark.py", *options)
    if done.returncode or "| Current |" not in done.stdout:
        raise StackError(f"The benchmark failed: {done.stderr[-2000:]}")
    print("  PASS  benchmark: current and previous engine measured")
    return done.stdout


# -- commands ------------------------------------------------------------------
def lint(_args):
    run_lint()


def unit(_args):
    run_unit()


def benchmark(_args):
    print(run_benchmark())


def test(args):
    stack = Stack("test")
    only = set(args.extra)
    known = set(native_suites()) | {"transactions", "lifecycle"}
    if only - known:
        raise StackError(f"Unknown suite. Choose from {', '.join(sorted(known))}")
    with stack.exclusive():
        extra = [check for name, check in (
            ("transactions", run_transactions), ("lifecycle", run_lifecycle))
            if not only or name in only]
        if not only or only & set(native_suites()):
            run_native(stack, only, extra)
        else:
            for check in extra:
                check(stack)


def upgrade(_args):
    stack = Stack("test")
    with stack.exclusive():
        run_upgrade(stack)


def scale(args):
    stack = Stack("test")
    with stack.exclusive():
        for row in run_scale(stack, tuple(map(int, args.extra)) or (8, 25, 62)):
            print(json.dumps(row, indent=1))


def browser(args):
    from browser import browser as journeys
    journeys(args)


def verify(_args):
    """Everything except packaging. Stops at the first failed group."""
    stack = Stack("test")
    with stack.exclusive():
        started = time.monotonic()
        with ThreadPoolExecutor(JOBS) as pool:
            jobs = [pool.submit(run_lint), pool.submit(run_unit),
                    pool.submit(prepare_template, stack)]
            unit_result = [job.result() for job in jobs][1]
        # The archive of the last release is not in Git, so a fresh clone cannot upgrade it.
        archive = ROOT / "releases" / PREVIOUS / f"shiftrescue-{PREVIOUS}.zip"
        upgrades = [run_upgrade] if archive.exists() else []
        native, transactions, lifecycle, *upgraded = run_native(
            stack, extra=[run_transactions, run_lifecycle, *upgrades])
        if not upgraded:
            print(f"  NOT RUN  upgrade: {archive.relative_to(ROOT)} is not here")
        run_offline_demo(stack)
        web = run_web(stack)
        # Alone, because these two measure time.
        rows = run_scale(stack, (8, 62))
        table = run_benchmark()
        summary = {
            "source": source_digest(), "addon_version": lifecycle["version"],
            "unit": unit_result["tests"], "native": native, "transactions": transactions["tests"],
            "lifecycle_records": lifecycle["records"], "browser": web,
            "upgrade": upgraded[0] if upgraded else "not run", "scale": rows,
            "cpus": len(CPUS), "jobs": JOBS, "skipped": 0, "seconds": round(time.monotonic() - started)}
        (STATE / "verify.json").write_text(json.dumps(summary, indent=2) + "\n")
        (STATE / "benchmark.md").write_text(table)
    total = summary["unit"] + native["tests"] + transactions["tests"]
    say(f"Verified: {total} tests ({summary['unit']} unit, {native['tests']} Odoo, "
        f"{transactions['tests']} transaction) and {web['checks']} browser checks, 0 skipped")


# -- release -------------------------------------------------------------------
PUBLIC = ("README.md", "CHANGELOG.md", "Makefile", "compose.yaml", "pyproject.toml", ".gitignore",
          ".dockerignore", ".github", "addons", "docker", "docs", "examples", "tests",
          "tests_browser", "tools")


def public_files():
    for name in PUBLIC:
        path = ROOT / name
        if not path.exists():
            raise StackError(f"{name} is missing from the release")
        for file in sorted(path.rglob("*")) if path.is_dir() else [path]:
            if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc":
                yield file


def source_digest():
    digest = hashlib.sha256()
    for file in public_files():
        # Evidence documents describe a revision, so they are not part of it.
        if "docs" not in file.relative_to(ROOT).parts and file.name != "README.md":
            digest.update(str(file.relative_to(ROOT)).encode() + b"\0" + file.read_bytes())
    return digest.hexdigest()


def package(_args):
    version = ast.literal_eval((ROOT / "addons" / ADDON / "__manifest__.py").read_text())["version"]
    secrets = [str(ROOT), str(Path.home())]
    for path in STATE.glob("*/credentials.json"):
        secrets += json.loads(path.read_text()).values()
    secrets += [path.read_text() for path in STATE.glob("*/db_password")]
    target = ROOT / "dist" / f"shiftrescue-{version}.zip"
    target.parent.mkdir(exist_ok=True)
    count = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in public_files():
            data = file.read_bytes()
            if any(secret.encode() in data for secret in secrets):
                raise StackError(f"{file.relative_to(ROOT)} contains a local path or credential")
            info = zipfile.ZipInfo(f"shiftrescue/{file.relative_to(ROOT)}", (2026, 1, 1, 0, 0, 0))
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            archive.writestr(info, data)
            count += 1
    checksum = hashlib.sha256(target.read_bytes()).hexdigest()
    target.with_suffix(".zip.sha256").write_text(f"{checksum}  {target.name}\n")
    say(f"{target.relative_to(ROOT)}: {count} files, sha256 {checksum}")
    return target, checksum


def rehearse(_args):
    """S12: use the package like a stranger would, on its own names and ports."""
    archives = sorted((ROOT / "dist").glob("shiftrescue-*.zip"))
    if not archives:
        raise StackError("Run make package first")
    archive = archives[-1]
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    base = STATE / "rehearsal" / time.strftime("%Y%m%d-%H%M%S")
    base.mkdir(parents=True)
    with zipfile.ZipFile(archive) as handle:
        handle.extractall(base)
    copy = base / "shiftrescue"
    # The upgrade check needs the previous release, which a package does not contain.
    shutil.copytree(ROOT / "releases" / PREVIOUS, copy / "releases" / PREVIOUS)
    tag = hashlib.sha256(str(copy.resolve()).encode()).hexdigest()[:8]
    steps = []
    try:
        for target in ("doctor", "demo", "incident", "verify", "stop"):
            started = time.monotonic()
            done = subprocess.run(["make", target], cwd=copy, capture_output=True, text=True)
            steps.append({"command": f"make {target}", "exit": done.returncode,
                          "seconds": round(time.monotonic() - started)})
            say(f"make {target}: exit {done.returncode} in {steps[-1]['seconds']}s")
            if done.returncode:
                print(done.stdout[-5000:], done.stderr[-3000:])
                raise StackError(f"make {target} failed in the extracted copy")
        port = int((copy / ".local" / "demo" / "port").read_text())
        verified = json.loads((copy / ".local" / "verify.json").read_text())
        evidence = {"archive": archive.name, "sha256": checksum, "steps": steps,
                    "demo_port": port, "projects": [f"shiftrescue-{tag}-demo",
                                                    f"shiftrescue-{tag}-test"],
                    "verify": verified}
        (ROOT / "dist" / "rehearsal.json").write_text(json.dumps(evidence, indent=2) + "\n")
    finally:
        # Only the two projects this rehearsal created, named after its directory.
        for mode in ("demo", "test"):
            subprocess.run(["docker", "compose", "-p", f"shiftrescue-{tag}-{mode}", "down",
                            "--volumes", "--remove-orphans"], capture_output=True)
        shutil.rmtree(base)


COMMANDS = {"browser": browser, "lint": lint, "unit": unit, "test": test,
            "verify": verify, "benchmark": benchmark, "scale": scale,
            "upgrade": upgrade, "package": package, "rehearse": rehearse}
