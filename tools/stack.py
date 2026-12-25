#!/usr/bin/env python3
"""Local lifecycle commands for ShiftRescue. Standard library only.

Every mode owns a separate Compose project, network, volume set, database and
secrets directory. Names derive from this directory, so two checkouts never
share a resource. Destructive cleanup is limited to disposable modes.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
TAG = hashlib.sha256(str(ROOT).encode()).hexdigest()[:8]
STATE = ROOT / ".local"
ADDON = "shift_rescue"
PREFERRED_PORT = {"demo": 38069, "test": 38169, "ui": 38269}
DISPOSABLE = {"test", "ui"}
ROLES = ("planner", "supervisor", "viewer", "operator")
CPUS = sorted(os.sched_getaffinity(0))
# Containers stay on the CPUs this command may use, as in: taskset -c 0,1 make verify
CPUSET = ",".join(map(str, CPUS)) if len(CPUS) < (os.cpu_count() or 1) else ""
JOBS = max(1, min(3, len(CPUS) // 4))  # Independent checks that run side by side.
LOCK_SECONDS = 3600


class StackError(Exception):
    pass


def say(text):
    print(f"[shiftrescue] {text}", flush=True)


def port_is_free(port):
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


class Stack:
    def __init__(self, mode):
        self.mode = mode
        self.project = f"shiftrescue-{TAG}-{mode}"
        self.database = f"shiftrescue_{mode}"
        self.dir = STATE / mode
        self.out = self.dir / "out"
        self.mounts = []  # Extra bind mounts for one-off containers.

    # -- state ---------------------------------------------------------------
    def prepare(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(STATE, 0o700)
        self.out.mkdir(exist_ok=True)
        os.chmod(self.out, 0o777)  # noqa: S103 - container users differ, the parent is private.
        password = self.dir / "db_password"
        if not password.exists():
            password.write_text(secrets.token_urlsafe(24))
        credentials = self.dir / "credentials.json"
        if not credentials.exists():
            logins = {role: secrets.token_urlsafe(12) for role in ("admin", *ROLES)}
            credentials.write_text(json.dumps(logins, indent=2) + "\n")
        for path in (password, credentials):
            os.chmod(path, 0o644)

    @property
    def port(self):
        path = self.dir / "port"
        if path.exists():
            return int(path.read_text())
        first = PREFERRED_PORT.get(self.mode, 38269)
        for port in range(first, first + 90):
            if port_is_free(port):
                path.write_text(str(port))
                return port
        raise StackError("No free loopback port in the project range")

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def credentials(self):
        return json.loads((self.dir / "credentials.json").read_text())

    def env(self):
        return {**os.environ, "SR_DATABASE": self.database, "SR_PORT": str(self.port),
                "SR_STATE_DIR": str(self.dir), "SR_FSYNC": "on" if self.mode == "demo" else "off",
                "SR_CPUSET": CPUSET}

    # -- compose -------------------------------------------------------------
    def compose(self, *args, check=True, **kwargs):
        command = ["docker", "compose", "-p", self.project, "-f", str(ROOT / "compose.yaml"), *args]
        done = subprocess.run(command, cwd=ROOT, env=self.env(), **kwargs)
        if check and done.returncode:
            raise StackError(f"docker compose {' '.join(args[:3])} exited with {done.returncode}")
        return done

    def running(self, service):
        done = self.compose("ps", "--status", "running", "--services", check=False,
                            capture_output=True, text=True)
        return service in done.stdout.split()

    def build(self, *services):
        """Build pinned images. Unchanged ones come from the local cache."""
        done = self.compose("--profile", "tools", "build", *services, check=False,
                            capture_output=True, text=True)
        if done.returncode:
            print((done.stdout + done.stderr)[-4000:])
            raise StackError(f"Could not build {', '.join(services)}")

    def up(self, *services):
        self.compose("up", "-d", "--wait", "--wait-timeout", "240", *services)

    def psql(self, sql, database="postgres"):
        done = self.compose("exec", "-T", "db", "psql", "-XAtU", "odoo", "-d", database,
                            "-v", "ON_ERROR_STOP=1", "-c", sql, capture_output=True, text=True)
        return done.stdout.strip()

    def task(self, *command, log=None, env=(), stdin=None):
        """Run a one-off Odoo container. Return (exit code, combined output)."""
        flags = [flag for pair in env for flag in ("-e", pair)]
        flags += [flag for mount in self.mounts for flag in ("-v", mount)]
        command = ["docker", "compose", "-p", self.project, "-f", str(ROOT / "compose.yaml"),
                   "run", "--rm", "--no-deps", "-T", *flags, "task", *command]
        process = subprocess.Popen(command, cwd=ROOT, env=self.env(), text=True, errors="replace",
                                   stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if stdin:
            process.stdin.write(stdin)
            process.stdin.close()
        lines = list(process.stdout)
        code = process.wait()
        output = "".join(lines)
        if log:
            (self.dir / log).write_text(output)
        return code, output

    @contextmanager
    def exclusive(self):
        """One command at a time per stack. A second one waits for its turn."""
        self.prepare()
        with open(self.dir / "lock", "w") as handle:
            started, told = time.monotonic(), False
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() - started > LOCK_SECONDS:
                        raise StackError(f"The {self.mode} stack is still in use") from None
                    if not told:
                        say(f"Waiting for another command on the {self.mode} stack")
                        told = True
                    time.sleep(1)
            yield

    # -- databases -----------------------------------------------------------
    def database_ready(self, name=None):
        sql = f"SELECT 1 FROM pg_database WHERE datname = '{name or self.database}'"
        if self.psql(sql) != "1":
            return False
        sql = "SELECT 1 FROM information_schema.tables WHERE table_name = 'ir_module_module'"
        if self.psql(sql, name or self.database) != "1":
            return False
        sql = f"SELECT state FROM ir_module_module WHERE name = '{ADDON}'"
        return self.psql(sql, name or self.database) == "installed"

    def drop_database(self, name):
        if self.mode not in DISPOSABLE:
            raise StackError(f"Refusing to drop a database in {self.mode} mode")
        self.psql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    def odoo(self, *args, database=None, log="odoo.log"):
        """Run Odoo once and reject errors that do not change its exit code."""
        code, output = self.task("odoo", "-d", database or self.database, "--no-http",
                                 "--stop-after-init", *args, log=log)
        bad = [line for line in output.splitlines()
               if re.search(r"\b(ERROR|CRITICAL)\b", line) or line.startswith("Traceback")]
        if code or bad:
            print(output[-6000:])
            raise StackError(f"Odoo failed (exit {code}, {len(bad)} error lines). "
                             f"Full log: {self.dir / log}")
        return output

    def script(self, name, *args, database=None, log="script.log"):
        """Run tools/<name> inside an Odoo environment and return its output."""
        code, output = self.task("python3", f"/mnt/tools/{name}", "--database",
                                 database or self.database, *args, log=log)
        if code:
            print(output[-6000:])
            raise StackError(f"{name} failed with exit {code}. Log: {self.dir / log}")
        return output

    def seed(self, *args, database=None):
        output = self.script("seed_demo.py", *args, database=database, log="seed.log")
        found = [line for line in output.splitlines() if line.startswith("SEED ")]
        if not found:
            print(output[-4000:])
            raise StackError("The seed script produced no summary")
        return json.loads(found[-1][5:])

    def destroy(self):
        if self.mode not in DISPOSABLE:
            raise StackError(f"Refusing to delete volumes in {self.mode} mode")
        self.compose("--profile", "tools", "down", "--volumes", "--remove-orphans")


# -- commands ----------------------------------------------------------------
def addon_digest(skip=()):
    digest = hashlib.sha256()
    for path in sorted((ROOT / "addons").rglob("*")):
        if path.is_file() and not {"__pycache__", *skip} & set(path.parts):
            digest.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def doctor(_args):
    problems = []

    def check(label, ok, detail, fatal=True):
        print(f"  {'ok  ' if ok else 'FAIL' if fatal else 'warn'}  {label}: {detail}")
        if not ok and fatal:
            problems.append(label)

    check("Python", sys.version_info >= (3, 10), sys.version.split()[0])
    docker = shutil.which("docker")
    check("Docker CLI", bool(docker), docker or "not found")
    if docker:
        info = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}} {{.MemTotal}}"],
                              capture_output=True, text=True)
        check("Docker engine", info.returncode == 0, info.stdout.strip() or info.stderr.strip()[:120])
        compose = subprocess.run(["docker", "compose", "version", "--short"],
                                 capture_output=True, text=True)
        check("Docker Compose", compose.returncode == 0, compose.stdout.strip() or "missing")
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        free = int(re.search(r"MemAvailable:\s+(\d+)", meminfo.read_text())[1]) / 1048576
        check("Available memory", free >= 3, f"{free:.1f} GiB, 3 GiB advised", fatal=False)
    check("CPUs", True, f"{len(CPUS)}, so {JOBS} of the independent checks run at a time")
    disk = shutil.disk_usage(ROOT).free / 2 ** 30
    check("Free disk", disk >= 10, f"{disk:.0f} GiB")
    port_file = STATE / "demo" / "port"
    port = int(port_file.read_text()) if port_file.exists() else PREFERRED_PORT["demo"]
    free = port_is_free(port)
    check("Demo port", True, f"{port} {'free' if free else 'in use, by this demo or another process'}")
    for name in ("addons/shift_rescue/__manifest__.py", "compose.yaml", "docker/odoo.conf",
                 "docker/odoo.Dockerfile", "docker/requirements/solver.txt"):
        check(name, (ROOT / name).exists(), "present")
    if problems:
        raise StackError("Fix first: " + ", ".join(problems))


def ensure_demo(stack):
    stack.prepare()
    if not (stack.running("odoo") or port_is_free(stack.port)):
        (stack.dir / "port").unlink()
        say(f"The previous port is taken. Using {stack.port}")
    stack.build("odoo", "task")
    stack.up("db")
    marker = stack.dir / "addon.sha256"
    digest = addon_digest()
    if not stack.database_ready():
        say("Installing Odoo, Manufacturing and ShiftRescue in a new database")
        stack.odoo("-i", ADDON, log="install.log")
    elif not marker.exists() or marker.read_text() != digest:
        say("The addon changed. Updating the existing demo database")
        stack.compose("stop", "odoo", "gateway")
        stack.odoo("-u", ADDON, log="update.log")
    marker.write_text(digest)


def demo(args):
    """The optional extra word selects a second, disposable development stack."""
    mode = args.extra[0] if args and args.extra else "demo"
    if mode not in ("demo", "ui"):
        raise StackError("Use demo or ui")
    stack = Stack(mode)
    ensure_demo(stack)
    summary = stack.seed()
    stack.up("odoo", "gateway")
    say(f"Demo ready at {stack.url}/odoo")
    say(f"Scenario {summary['scenario']} is a draft. {summary['workorders']} work orders "
        f"on {summary['day']}")
    say("Logins: make credentials")


def incident(_args):
    stack = Stack("demo")
    stack.prepare()
    if not stack.running("odoo"):
        demo(None)
    summary = stack.seed("--incident")
    say(f"Binding A is lost for 90 minutes on {summary['day']}")
    say(f"Open {stack.url}{summary['path']} as the planner")


def shop(args):
    """A larger synthetic plant in the demo database, with four prepared scenarios."""
    orders = int(args.extra[0]) if args.extra else 12
    if not 1 <= orders <= 62:
        raise StackError("Choose between 1 and 62 orders. Each one has four operations")
    stack = Stack("demo")
    stack.prepare()
    if not stack.running("odoo"):
        demo(None)
    summary = stack.seed("--shop", str(orders))
    say(f"The print shop has {summary['orders']} orders and {summary['workorders']} work orders")
    say(f"Open {stack.url}/odoo/shift-rescue as the planner. The first case is "
        f"{summary['scenario']}")


def credentials(_args):
    stack = Stack("demo")
    if not (stack.dir / "credentials.json").exists():
        raise StackError("Run make demo first")
    print(f"{stack.url}/odoo")
    for role, password in stack.credentials.items():
        print(f"  {role:<11} {password}")


def stop(_args):
    for mode in ("demo", "ui", "test"):
        stack = Stack(mode)
        if stack.dir.exists():
            stack.prepare()
            stack.compose("--profile", "tools", "stop")
    say("Stopped. The demo database is preserved")


def main():
    # Imported here so that lifecycle commands never depend on test code.
    import verify
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = {"doctor": doctor, "demo": demo, "incident": incident, "shop": shop,
                "credentials": credentials, "stop": stop, **verify.COMMANDS}
    parser.add_argument("command", choices=sorted(commands))
    parser.add_argument("extra", nargs="*")
    args = parser.parse_args()
    started = time.monotonic()
    try:
        commands[args.command](args)
    except StackError as error:
        print(f"[shiftrescue] FAILED: {error}", file=sys.stderr)
        return 1
    say(f"{args.command} finished in {time.monotonic() - started:.0f}s")
    return 0


if __name__ == "__main__":
    sys.modules.setdefault("stack", sys.modules["__main__"])
    sys.exit(main())
