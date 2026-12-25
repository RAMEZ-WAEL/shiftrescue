"""Shared helpers for the browser journeys. Expected values are read over JSON-RPC."""
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from pypdf import PdfReader

BASE = os.environ["SR_BASE_URL"]
OUT = Path(os.environ["SR_OUT"]) / "browser"
CREDENTIALS = json.loads(Path(os.environ["SR_CREDENTIALS"]).read_text())
ZONE = "Europe/Brussels"  # The plant's zone, so screenshots show shop floor time.
WIDE = {"width": 1440, "height": 1000}
SEARCH_MS = 60000


class Checks:
    """Named results. A failed check stops its journey, not the whole run."""

    def __init__(self):
        self.names = []

    def __call__(self, name, condition, detail=""):
        assert condition, f"{name}: {detail}"
        self.names.append(name)

    def equal(self, name, found, expected):
        self(name, found == expected, f"found {found!r}, expected {expected!r}")


class RpcError(Exception):
    def __init__(self, error):
        self.kind = error["data"]["name"].rsplit(".", 1)[-1]
        super().__init__(error["data"]["message"])


class User:
    """One signed-in person with an own browser context and a JSON-RPC client."""

    def __init__(self, browser, login, viewport=None, **options):
        self.login = login
        self.errors = []
        self.context = browser.new_context(
            base_url=BASE, viewport=viewport or WIDE, timezone_id=ZONE, locale="en-US",
            reduced_motion="reduce", **options)
        self.context.set_default_timeout(20000)
        self.context.set_default_navigation_timeout(90000)  # Odoo compiles its assets once.
        self.authenticate()
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda error: self.errors.append(f"page: {error}"))
        self.page.on("console", self._console)

    def _console(self, message):
        if message.type == "error":
            self.errors.append(f"console: {message.text}")

    def authenticate(self):
        self.post("/web/session/authenticate", {
            "db": os.environ["SR_DATABASE"], "login": self.login, "password": CREDENTIALS[self.login]})

    def post(self, path, params):
        answer = self.context.request.post(path, data=json.dumps(
            {"jsonrpc": "2.0", "method": "call", "params": params}),
            headers={"Content-Type": "application/json"}).json()
        if "error" in answer:
            raise RpcError(answer["error"])
        return answer.get("result")  # Odoo leaves out an empty result.

    def call(self, model, method, *args, **kwargs):
        return self.post(f"/web/dataset/call_kw/{model}/{method}", {
            "model": model, "method": method, "args": args, "kwargs": kwargs})

    # -- ShiftRescue ------------------------------------------------------------
    def workspace(self, scenario):
        return self.call("shift.rescue.scenario", "get_workspace", [scenario])

    def open(self, scenario):
        """Open the comparison the way a reload or a bookmark does."""
        self.page.goto(f"/odoo/{scenario}/action-shift_rescue.workspace")
        self.page.locator(".o_sr_body").wait_for()

    def compare(self):
        """Search with the inputs on screen and wait for the new result."""
        body = self.page.locator(".o_sr_body")
        previous = body.get_attribute("data-run")
        self.page.locator("button[name=compare]").click()
        self.page.locator(
            f".o_sr_body:not([data-run='{previous}'])[data-state=simulated] .o_sr_comparison"
        ).wait_for(timeout=SEARCH_MS)

    def option(self, limit):
        return self.page.locator(f"input[data-kind=search][data-limit='{limit}']")

    def choose(self, limit):
        """Select a limit and wait until the page shows it."""
        self.option(limit).check()
        self.shows(limit)

    def shows(self, limit):
        self.page.locator(f".o_sr_chosen input[data-kind=search][data-limit='{limit}']").wait_for()

    def fact(self, name):
        return self.page.locator(f"[data-fact={name}]").inner_text()

    def close(self):
        self.context.close()


def serve(page, change):
    """Let the page read the server's answer after ``change`` has altered a copy of it."""
    def answer(route):
        body = route.fetch().json()
        change(body["result"])
        route.fulfill(json=body)
    page.route("**/get_workspace", answer)


def serve_only(page, data):
    page.route("**/get_workspace", lambda route: route.fulfill(
        json={"jsonrpc": "2.0", "id": 0, "result": data}))


AXE = Path("/opt/axe/axe.min.js")
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa", "best-practice"]


def accessible(check, page, state):
    """No axe-core finding in our own page. Odoo's menu bar and breadcrumb are outside it."""
    if not page.evaluate("typeof window.axe === 'object'"):
        page.add_script_tag(path=AXE)
    found = page.evaluate("""async tags => {
        const result = await axe.run({ include: ['.o_sr_page'] },
                                     { runOnly: { type: 'tag', values: tags } });
        return { passes: result.passes.length,
                 violations: result.violations.map(rule => [rule.id, rule.help,
                    rule.nodes.slice(0, 3).map(node => node.target.join(' '))]) }; }""", AXE_TAGS)
    check(f"axe-core ran on the page: {state}", found["passes"] > 5, found)
    check.equal(f"axe-core finds no violation: {state}", found["violations"], [])


def draft_values(planner, seed):
    """Input values of the seeded incident, read from Odoo."""
    names = ["outage_start", "outage_end", "horizon_start", "horizon_end"]
    row = planner.call("shift.rescue.scenario", "read", [seed["scenario_id"]], names)[0]
    return {**{name: row[name] for name in names}, "workcenter_id": seed["centers"]["a"]}


def new_draft(planner, seed, reason, **changes):
    """Another draft on the same work orders. Previews never block each other."""
    values, works = draft_values(planner, seed), seed["work"]
    [scenario] = planner.call("shift.rescue.scenario", "create", [{
        **values, "reason": reason, "max_changes": 4, **changes, "line_ids": [
            [0, 0, {"workorder_id": work, "locked": label.startswith("101")}]
            for label, work in works.items()]}])
    return scenario


def native(admin, seed):
    """The six work orders exactly as Odoo stores them, by label."""
    rows = admin.call("mrp.workorder", "read", list(seed["work"].values()), [
        "date_start", "date_finished", "workcenter_id", "state", "duration_expected", "leave_id"])
    labels = {work: label for label, work in seed["work"].items()}
    return {labels[row["id"]]: row for row in rows}


def slots(rows, seed):
    """{'102-B': ('b', '09:00', '10:00')} in plant time, for literal expectations."""
    centers = {number: key for key, number in seed["centers"].items()}

    def local(text):
        moment = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        return moment.astimezone(ZoneInfo(ZONE)).strftime("%H:%M")
    return {label: (centers[row["workcenter_id"][0]], local(row["date_start"]),
                    local(row["date_finished"])) for label, row in rows.items()}


def bars(page):
    """Every bar on the timeline as (version, operation, center, start, end)."""
    return sorted(tuple(bar) for bar in page.locator(".o_sr_bar").evaluate_all(
        "bars => bars.map(b => [b.dataset.version, b.dataset.op, b.dataset.center,"
        " b.dataset.start, b.dataset.end])"))


def server_bars(data, limit):
    """The same list, built from the server's answer."""
    run = data["run"]
    option = next(c for c in run["candidates"] if c["kind"] == "search" and c["limit"] == limit)
    planned = option["slots"] or {}
    return sorted(
        [("original", op["key"], op["center"], op["start"], op["end"])
         for op in run["operations"]]
        + [("proposed", key, slot["center"], slot["start"], slot["end"])
           for key, slot in planned.items()])


def pdf_text(content):
    """Text without spaces, because PDF extraction splits words unpredictably."""
    assert content.startswith(b"%PDF-"), content[:80]
    reader = PdfReader(io.BytesIO(content))
    return re.sub(r"\s", "", "".join(page.extract_text() for page in reader.pages))
