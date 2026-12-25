"""Journeys for several stops, what-if, languages, themes, large plans and failures.

Like the ones in journeys.py, each can run on its own.
"""
import base64
import json
import os
import re
import time

from playwright.sync_api import expect

from journeys import COMPARISON, OVERFLOW, SMALL, finish
from support import (OUT, SEARCH_MS, WIDE, RpcError, User, accessible, bars, native,
                     new_draft, pdf_text, serve, serve_only, server_bars)
from synthetic import workspace

MODEL = "shift.rescue.scenario"
FITS = {"page": 0, "body": 0, "wide": []}
LIVE = ".o_sr_page > [role=status][aria-live=polite]"


def pick(page, period, station, start=None, end=None):
    """Fill one row of the inputs the way a person does."""
    row = page.locator("[data-period]").nth(period)
    row.locator("select").select_option(label=station)
    for name, value in (("start", start), ("end", end)):
        if value:
            field = row.locator(f"input[id$=_{name}]")
            text = field.input_value()
            field.fill(re.sub(r"\d\d:\d\d [AP]M", value, text))
            field.press("Tab")


def assumptions(browser, check, seed):
    """Two stops at once, then extra working time that can only be a what-if."""
    planner = User(browser, "planner")
    page = planner.page
    scenario = new_draft(planner, seed, "Power fault on two stations")
    planner.open(scenario)
    check.equal("further inputs stay out of sight until they are needed",
                page.locator("[data-period]").count(), 0)
    accessible(check, page, "draft")

    page.get_by_role("button", name="Add another stop").click()
    expect(page.locator("[data-group=stop] select")).to_be_focused()
    page.locator("button[name=compare]").click()
    expect(page.locator(".o_sr_inputs [role=alert]")).to_contain_text("Choose a station in every row")
    pick(page, 0, "Packing", "11:30 AM", "12:00 PM")
    planner.compare()
    data = planner.workspace(scenario)
    check.equal("the server stores the second stop",
                [(row["kind"], row["center"]) for row in data["scenario"]["periods"]],
                [("stop", "Packing")])
    check.equal("both stops are named in the header", page.locator(".o_sr_outage").count(), 2)
    check.equal("both stops are on the timeline",
                page.locator("[data-block=outage]").count(), len(data["run"]["stops"]))
    check.equal("the comparison with two stops can be proposed",
                page.locator("button[name=submit]").count(), 1)

    # Extra time. The result is marked, explained and cannot be proposed.
    page.get_by_role("button", name="Try extra working time").click()
    pick(page, 1, "Binding B")
    page.locator("#sr_limit").fill("400")
    page.locator("button[name=compare]").click()
    expect(page.locator(".o_sr_inputs [role=alert]")).to_contain_text("from 0 to 250")
    page.locator("#sr_limit").fill("250")
    expect(page.locator("[data-fact=window]")).to_contain_text("The planning window grows to")
    accessible(check, page, "edited inputs")
    planner.compare()
    data = planner.workspace(scenario)
    check("the run is a what-if with a limit no larger than the plan",
          data["run"]["what_if"] and data["scenario"]["max_changes"] == 250
          and data["run"]["limits"][-1] == 6, data["run"]["limits"])
    check("the planning window grew with the extra time",
          data["scenario"]["horizon"]["end"] >= data["run"]["extra"][0]["end"], data["scenario"])
    note = page.locator(".o_sr_whatif")
    expect(note).to_contain_text("These results assume extra working time: Binding B")
    expect(note).to_contain_text("not in the Odoo calendar")
    check.equal("the marker is repeated on the schedule and the operations",
                page.locator("h2 + .o_sr_whatif_tag").count(), 2)
    check("a what-if offers a next step instead of a proposal",
          page.locator("button[name=submit]").count() == 0
          and page.locator("button[name=drop_assumption]").is_visible())
    expect(page.locator("[data-block=extra]")).to_have_count(1)
    try:
        planner.call(MODEL, "action_submit", [scenario], data["run"]["candidates"][-2]["id"], "x")
        answer = "accepted"
    except RpcError as error:
        answer = str(error)
    check("the server refuses to take a what-if as a proposal", "assumes extra" in answer, answer)
    check.equal("one primary action in a what-if",
                page.locator(".o_sr_page .btn-primary:visible").count(), 1)
    accessible(check, page, "what-if")
    page.screenshot(path=OUT / "whatif.png")

    # Tablet and phone.
    page.set_viewport_size({"width": 820, "height": 1180})
    page.locator(".o_sr_timeline").wait_for()
    check.equal("the what-if fits at 820 px", page.evaluate(OVERFLOW), FITS)
    page.set_viewport_size({"width": 390, "height": 844})
    check.equal("the what-if fits at 390 px", page.evaluate(OVERFLOW), FITS)
    check.equal("no small target in the what-if at 390 px", page.evaluate(SMALL), [])
    accessible(check, page, "what-if, narrow")
    page.set_viewport_size(WIDE)

    # The next step removes only the assumption.
    old = page.locator(".o_sr_body").get_attribute("data-run")
    page.locator("button[name=drop_assumption]").click()
    page.locator(f".o_sr_body:not([data-run='{old}'])[data-state=simulated] {COMPARISON}").wait_for(
        timeout=SEARCH_MS)
    kinds = [row["kind"] for row in planner.workspace(scenario)["scenario"]["periods"]]
    check("comparing without extra time makes a proposal possible again",
          kinds == ["stop"] and page.locator(".o_sr_whatif").count() == 0
          and page.locator("button[name=submit]").count() == 1, kinds)
    finish(check, "assumptions", planner)


def states(browser, check, seed):
    """Searching, connection lost, errors, own proposal and failures."""
    planner = User(browser, "planner")
    page = planner.page
    scenario = new_draft(planner, seed, "States of the page")
    page.goto("/odoo/action-shift_rescue.workspace")
    expect(page.get_by_role("heading", name="No recovery is selected")).to_be_visible()
    check("without a recovery the page says how to open one",
          page.get_by_role("button", name="Recovery scenarios").is_visible())

    # A first load that fails, then works.
    page.route("**/get_workspace", lambda route: route.fulfill(status=200, json={
        "jsonrpc": "2.0", "id": 0, "error": {"code": 200, "message": "Odoo Server Error", "data": {
            "name": "odoo.exceptions.UserError", "message": "The database is busy.",
            "arguments": [], "context": {}, "debug": ""}}}))
    page.goto(f"/odoo/{scenario}/action-shift_rescue.workspace")
    expect(page.get_by_role("alert")).to_contain_text("The database is busy.")
    page.unroute("**/get_workspace")
    page.get_by_role("button", name="Try again").click()
    page.locator(".o_sr_body").wait_for()
    check("a failed load explains itself and can be repeated", True)

    # Searching, as reported by the server.
    planner.compare()
    run = planner.workspace(scenario)["run"]
    status = {"value": "queued"}

    def searching(data):
        data["scenario"]["state"] = "queued"
        data["permissions"].update(edit=False, submit=False)
        data["run"].update(status=status["value"], candidates=[])
    serve(page, searching)
    page.get_by_role("button", name="Refresh").click()
    expect(page.locator(".o_sr_searching")).to_contain_text("Waiting for the search to start.")
    status["value"] = "running"
    expect(page.locator(".o_sr_searching")).to_contain_text("Searching for plans with up to 4 changes.")
    expect(page.locator(".o_sr_searching")).to_contain_text(f"after {run['time_limit']} s at the latest")
    first = page.locator(".o_sr_elapsed").inner_text()
    expect(page.locator(".o_sr_elapsed")).not_to_have_text(first)
    check("a search shows its status, its time limit and the time it has taken", True)
    check.equal("inputs are locked while searching", page.locator("#sr_limit").is_disabled(), True)
    page.unroute("**/get_workspace")
    page.locator(COMPARISON).wait_for()
    expect(page.locator(LIVE)).to_contain_text("Comparison finished. 3 operations have to move")
    check("the end of the search is announced", True)

    # A failed search.
    def failed(data):
        data["scenario"]["state"] = "draft"
        data["run"].update(status="failed", candidates=[],
                           error="The search process was interrupted. Run it again.")
    serve(page, failed)
    page.get_by_role("button", name="Refresh").click()
    expect(page.locator(".o_sr_notice")).to_contain_text("The search process was interrupted.")
    check("after a failed search the inputs can be used again",
          page.locator("button[name=compare]").is_enabled())
    page.unroute("**/get_workspace")
    page.get_by_role("button", name="Refresh").click()
    page.locator(COMPARISON).wait_for()

    # The connection goes away and comes back.
    planner.context.set_offline(True)
    page.locator("button[name=submit]").click()
    expect(page.locator(".o_sr_decision [role=alert]")).to_contain_text("before Odoo answered")
    expect(page.locator(".o_sr_about [role=alert]")).to_contain_text("What you see may be out of date.")
    check("a lost connection keeps the comparison on screen", page.locator(COMPARISON).is_visible())
    planner.context.set_offline(False)
    expect(page.locator(".o_sr_about [role=alert]")).to_have_count(0, timeout=20000)
    expect(page.locator(LIVE)).to_have_text("The connection is back.")
    check("the page reconnects without a reload",
          page.locator(".o_sr_body").get_attribute("data-state") == "simulated")
    lost = [error for error in planner.errors if "ERR_INTERNET_DISCONNECTED" in error]
    check("the only browser errors come from the lost connection", lost == planner.errors,
          planner.errors)
    planner.errors.clear()

    # The planner is also a supervisor. The server still wants a second person.
    admin = User(browser, "admin")
    [person] = admin.call("res.users", "search", [["login", "=", "planner"]])
    [group] = [row["res_id"] for row in admin.call("ir.model.data", "search_read", [
        ["module", "=", "shift_rescue"], ["name", "=", "group_supervisor"]], ["res_id"])]
    planner.choose(3)
    page.locator("button[name=submit]").click()
    page.locator(".o_sr_body[data-state=submitted]").wait_for()
    admin.call("res.users", "write", [person], {"group_ids": [[4, group]]})
    try:
        planner.open(scenario)
        expect(page.locator(".o_sr_waiting")).to_contain_text("another supervisor has to decide")
        check.equal("nobody can approve their own plan on the page",
                    page.locator("button[name=approve], button[name=start_reject]").count(), 0)
        try:
            data = planner.workspace(scenario)
            chosen = next(row for row in data["run"]["candidates"]
                          if row["id"] == data["selected_candidate_id"])
            planner.call(MODEL, "action_approve", [scenario], chosen["digest"])
            kind = "allowed"
        except RpcError as error:
            kind = error.kind
        check.equal("the server refuses it as well", kind, "AccessError")
    finally:
        admin.call("res.users", "write", [person], {"group_ids": [[3, group]]})

    # The reviewer's view, and an apply that Odoo could not store.
    supervisor = User(browser, "supervisor")
    supervisor.open(scenario)
    accessible(check, supervisor.page, "submitted, as reviewer")

    def refused(data):
        data["scenario"].update(state="failed", state_label="Failed",
                                decision_note="Odoo could not store the plan. Every change was undone.")
        data["permissions"].update(approve=False, reject=False)
    serve(supervisor.page, refused)
    supervisor.page.get_by_role("button", name="Refresh").click()
    notice = supervisor.page.locator(".o_sr_notice")
    expect(notice).to_contain_text("Not applied. Odoo could not store the plan.")
    expect(notice).to_contain_text("Nothing was changed in Odoo.")
    accessible(check, supervisor.page, "failed")
    check("a failed apply says that nothing was changed", True)
    finish(check, "states", planner, supervisor, admin)


# -- languages and themes --------------------------------------------------------------

DARK_URL = "/shift_rescue_check/dark.scss"
# Odoo Community fills its dark bundle with the light palette. This one exists only for
# the check. It redefines the same variables that a real dark theme redefines.
DARK_PALETTE = """
$o-webclient-color-scheme: dark; $o-white: #1b1d26; $o-black: #ffffff;
$o-gray-100: #1f222c; $o-gray-200: #323746; $o-gray-300: #454b5e; $o-gray-400: #596079;
$o-gray-500: #767e96; $o-gray-600: #989fb3; $o-gray-700: #bcc2d0; $o-gray-800: #d5d9e2;
$o-gray-900: #eceef3; $o-view-background-color: #262a36; $o-action: #a08fd6;
$o-danger: #ff6b76; $o-success: #3fc77a; $o-warning: #f5b83d; $o-main-text-color: #eceef3;
$o-main-headings-color: #ffffff; $o-main-link-color: #b9aae6;
$o-component-active-color: #ffffff;
"""


def dark_bundle(admin):
    """Put the test palette into Odoo's own dark bundle. Nothing else loads that bundle."""
    palette = base64.b64encode(DARK_PALETTE.encode()).decode()
    known = admin.call("ir.attachment", "search", [["url", "=", DARK_URL]])
    if known:
        admin.call("ir.attachment", "write", known, {"datas": palette})
        return
    admin.call("ir.attachment", "create", [{
        "name": "dark.scss", "url": DARK_URL, "type": "binary", "mimetype": "text/scss",
        "datas": palette}])
    admin.call("ir.asset", "create", [{
        "name": "ShiftRescue dark check", "bundle": "web.assets_web_dark", "directive": "before",
        "target": "web/static/src/scss/primary_variables.scss", "path": DARK_URL}])


def use_dark(page):
    """What Odoo does when ir.http.color_scheme() returns dark: the other stylesheet."""
    def swap(route):
        url = re.sub(r"/web/assets/\w+/web\.assets_web\.", "/web/assets/dark000/web.assets_web_dark.",
                     route.request.url)
        route.fulfill(response=route.fetch(url=url, timeout=90000))
    page.route(re.compile(r"/web/assets/\w+/web\.assets_web\.[\w.]*css"), swap)


def arabic(admin):
    """Install Arabic once. Odoo then loads the addon's own translation."""
    [lang] = admin.call("res.lang", "search_read", [
        ["code", "=", "ar_001"], ["active", "in", [True, False]]], ["active"])
    if not lang["active"]:
        [wizard] = admin.call("base.language.install", "create", [{"lang_ids": [[6, 0, [lang["id"]]]]}])
        admin.call("base.language.install", "lang_install", [wizard])


LATIN = """() => { const found = [];
  const names = [/NB\\/\\d+(-\\d+)?/g, /SR\\/\\d+/g, /Binding [AB]/g, /Bind|Packing|Pack/g,
    /Notebook [\\d-]+/g, /Pat Planner/g, /Europe\\/Brussels/g, /Odoo/g, /Arabic check/g];
  const walker = document.createTreeWalker(document.querySelector('.o_sr_page'), NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) { const text = walker.currentNode.data.trim();
    if (!/[A-Za-z]{3,}/.test(text) || !walker.currentNode.parentElement.checkVisibility()) continue;
    const rest = names.reduce((left, name) => left.replace(name, ''), text);
    if (/[A-Za-z]{3,}/.test(rest)) found.push(text.slice(0, 80)); }
  return found; }"""


def languages(browser, check, seed):
    """Arabic from right to left, a dark palette, high contrast and the spoken structure."""
    admin = User(browser, "admin")
    planner = User(browser, "planner")
    page = planner.page
    scenario = new_draft(planner, seed, "Arabic check")
    planner.open(scenario)
    planner.compare()

    # What a screen reader gets, in English.
    suffix = f"-{seed['batch']}" if seed["batch"] > 1 else ""
    expect(page.locator(".o_sr_options")).to_match_aria_snapshot("""
      - radiogroup "Largest number of operations that may change":
        - radio "Up to 0 changes No plan exists"
        - radio "Up to 1 change No plan exists"
        - radio "Up to 2 changes 1 late, 60 min"
        - radio "Up to 3 changes 0 late, 0 min" [checked]
        - radio "Up to 4 changes 0 late, 0 min"
        - radio "Delay in place 1 late, 90 min"
    """)
    expect(page.locator(".o_sr_center").nth(1)).to_match_aria_snapshot(f"""
      - group "Binding B":
        - button "NB/103{suffix} Bind, original slot, Binding B, 9:00 AM to 10:00 AM, moves away"
        - button "NB/102{suffix} Bind, proposed slot, Binding B, 9:00 AM to 10:00 AM, changed"
        - button "NB/103{suffix} Bind, proposed slot, Binding B, 10:00 AM to 11:00 AM, changed"
    """)
    expect(page.locator(".o_sr_operations")).to_match_aria_snapshot("""
      - heading "Operations" [level=2]
      - checkbox "Changed only"
      - table "Operations":
        - rowgroup:
          - row "Operation Original slot Proposed slot Order due Why Commitment"
    """)
    check("options, timeline and table have the expected spoken structure", True)
    page.locator("[data-view=changed_only]").click()
    expect(page.locator("tr[data-row]")).to_have_count(3)
    check("the filter shows the changed operations only", True)

    # One tab stop, then arrows.
    first = page.locator(".o_sr_bar[tabindex='0']")
    check.equal("the timeline is one tab stop", first.count(), 1)
    first.focus()
    page.keyboard.press("End")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    focused = page.evaluate("document.activeElement.getAttribute('aria-label')")
    check("the arrow keys move between lanes", "Binding B" in focused, focused)
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowRight")
    focused = page.evaluate("document.activeElement.getAttribute('aria-label')")
    check("the arrow keys move along a lane",
          "Bind, proposed slot, Binding B, 10:00 AM" in focused, focused)
    page.keyboard.press("Enter")
    expect(page.locator(".o_sr_detail")).to_contain_text("Chain: a station stop, then")
    check("Enter explains the chain that led to a move", True)
    page.locator("[data-view=original]").click()
    expect(page.locator(".o_sr_bar[data-version=original]")).to_have_count(0)
    check("original slots can be hidden", True)

    # Windows high contrast and paper.
    page.locator("[data-view=original]").click()
    expect(page.locator(".o_sr_bar[data-version=original]")).to_have_count(6)
    page.emulate_media(forced_colors="active")
    accessible(check, page, "high contrast")
    page.locator(".o_sr_schedule").screenshot(path=OUT / "contrast.png")
    page.emulate_media(forced_colors="none")
    page.emulate_media(media="print")
    check("paper shows the plan without controls",
          page.locator(".o_sr_timeline").is_visible() and not page.locator(".o_sr_inputs").is_visible()
          and not page.locator("button[name=submit]").is_visible())
    page.emulate_media(media="screen")

    # The dark palette.
    dark_bundle(admin)
    use_dark(page)
    planner.open(scenario)
    ground = page.evaluate("getComputedStyle(document.querySelector('.o_sr_page')).backgroundColor")
    check.equal("the dark palette reaches the page", ground, "rgb(38, 42, 54)")
    page.locator(".o_sr_bar[data-version=proposed]").last.click()
    accessible(check, page, "dark palette")
    page.screenshot(path=OUT / "dark.png")

    # Arabic.
    arabic(admin)
    [person] = admin.call("res.users", "search", [["login", "=", "planner"]])
    admin.call("res.users", "write", [person], {"lang": "ar_001"})
    try:
        reader = User(browser, "planner")
        page = reader.page
        reader.open(scenario)
        page.locator(COMPARISON).wait_for()
        page.locator(".o_sr_bar[data-version=proposed]").last.click()
        check.equal("the page runs from right to left",
                    page.evaluate("getComputedStyle(document.querySelector('.o_sr_page')).direction"), "rtl")
        check.equal("no English sentence is left on the Arabic page", page.evaluate(LATIN), [])
        lefts = page.locator(".o_sr_bar[data-version=original]").evaluate_all(
            "bars => bars.map(b => [b.dataset.start, b.getBoundingClientRect().right])")
        lefts.sort()
        check("time runs from right to left, like the calendar in Odoo",
              lefts[0][1] > lefts[-1][1], lefts)
        check.equal("Arabic and English show the same slots", bars(page),
                    server_bars(reader.workspace(scenario), 3))
        page.locator(".o_sr_bar[tabindex='0']").focus()
        page.locator(".o_sr_bar[data-version=proposed]").nth(1).focus()
        page.keyboard.press("ArrowLeft")
        later = page.evaluate("document.activeElement.dataset.start")
        page.keyboard.press("ArrowRight")
        check("the left arrow moves to later work", later > page.evaluate(
            "document.activeElement.dataset.start"), later)
        check.equal("nothing overflows in Arabic", page.evaluate("""() => {
            const body = document.querySelector('.o_sr_page');
            return [document.documentElement.scrollWidth - innerWidth,
                    body.scrollWidth - body.clientWidth]; }"""), [0, 0])
        accessible(check, page, "Arabic")
        page.screenshot(path=OUT / "arabic.png")
        page.set_viewport_size({"width": 390, "height": 844})
        accessible(check, page, "Arabic, narrow")
        check.equal("no small target in Arabic at 390 px", page.evaluate(SMALL), [])
        page.screenshot(path=OUT / "arabic_narrow.png")
        answer = reader.context.request.get(f"/report/pdf/shift_rescue.report_handover/{scenario}")
        (OUT / "handover_arabic.pdf").write_bytes(answer.body())
        text = pdf_text(answer.body())
        check("the Arabic handover keeps names and times readable",
              all(part in text for part in ("NB/102", "BindingB", "09:00", "10:00")), text[:300])
        finish(check, "languages in Arabic", reader)
    finally:
        admin.call("res.users", "write", [person], {"lang": "en_US"})
    finish(check, "languages", planner, admin)


# -- large plans --------------------------------------------------------------------------

DRAWN = """async selector => { const started = performance.now();
  document.querySelector(selector).click();
  await new Promise(done => requestAnimationFrame(() => setTimeout(done)));
  return Math.round(performance.now() - started); }"""
SLOW_MS = 1500  # A generous ceiling for a busy test machine. The usual time is about 0.1 s.


def large(browser, check, seed):
    """250 operations on seven stations over several days, with an invented answer."""
    planner = User(browser, "planner")
    page = planner.page
    data = workspace(250)
    serve_only(page, data)
    started = time.monotonic()
    planner.open(1)
    print(f"  250 operations opened in {time.monotonic() - started:.1f} s")
    check("a long list starts with the changed operations",
          page.locator("[data-view=changed_only]").get_attribute("aria-checked") == "true"
          and page.locator("tr[data-row]").count() < 100)
    check("a plan over several days opens on the day of the stop",
          "Mar 1" in page.locator("[data-view=day] option:checked").inner_text())
    monday = page.locator(".o_sr_bar").count()
    page.locator("[data-view=next_day]").click()
    page.locator("[data-view=previous_day]:not(:disabled)").wait_for()
    check("the next day shows other work",
          "Mar 2" in page.locator("[data-view=day] option:checked").inner_text()
          and 0 < page.locator(".o_sr_bar").count() < 500 and monday < 500)
    page.locator("[data-view=day]").select_option("")
    expect(page.locator(".o_sr_bar")).to_have_count(500)
    check("all days show every bar of both versions", True)
    page.locator("[data-view=changed_only]").click()
    expect(page.locator("tr[data-row]")).to_have_count(250)
    check("every operation can be listed", True)
    times = {f"limit {limit}": page.evaluate(DRAWN, f"input[data-limit='{limit}']")
             for limit in (20, 60)}
    times["zoom"] = page.evaluate(DRAWN, "[data-view=zoom_in]")
    times["select a bar"] = page.evaluate(DRAWN, ".o_sr_bar")
    print(f"  Drawing 250 operations and 500 bars, in ms: {times}")
    check("the page answers quickly with everything on screen", max(times.values()) < SLOW_MS, times)
    page.locator(".o_sr_timeline").evaluate("element => { element.scrollLeft = 1500; }")
    name, frame = (page.locator(target).first.bounding_box()
                   for target in ("[data-center] .o_sr_name", ".o_sr_timeline"))
    check("station names stay in view while scrolling", abs(name["x"] - frame["x"]) < 2, (name, frame))
    check.equal("nothing overflows with 250 operations", page.evaluate(OVERFLOW), FITS)
    planner.choose(60)
    expect(page.locator("[data-fact=proof]")).to_contain_text("orders will be late in any plan")
    expect(page.locator("[data-fact=proof]")).to_contain_text("This plan is valid, but not proven best.")
    check("a proven minimum is given in plain words", True)
    check("the page does not judge limits that were not tried",
          "A larger one was not tried" in planner.fact("next"), planner.fact("next"))
    accessible(check, page, "250 operations")
    page.locator("[data-view=changed_only]").click()
    expect(page.locator("tr[data-row]")).to_have_count(60)
    page.set_viewport_size({"width": 390, "height": 844})
    check.equal("the large plan fits at 390 px", page.evaluate(OVERFLOW), FITS)
    finish(check, "large", planner)


def shop(browser, check, seed):
    """A real comparison of a print shop: 48 operations, seven stations, two stops."""
    planner = User(browser, "planner")
    page = planner.page
    scenario = json.loads(os.environ["SR_SHOP"])["scenarios"]["two_stops"]
    planner.call(MODEL, "write", [scenario], {"max_changes": 8, "time_limit": 20})
    planner.open(scenario)
    planner.compare()
    run = planner.workspace(scenario)["run"]
    check.equal("the print shop has 48 operations", len(run["operations"]), 48)
    if page.locator("[data-view=changed_only]").get_attribute("aria-checked") == "true":
        page.locator("[data-view=changed_only]").click()
    expect(page.locator("tr[data-row]")).to_have_count(48)
    lines = planner.call("mrp.workorder", "search_count", [
        ["id", "in", [int(op["key"].split(":")[1]) for op in run["operations"]]]])
    check.equal("every listed operation is a work order in Odoo", lines, 48)
    expect(page.locator(".o_sr_timeline")).to_be_visible()
    check.equal("nothing overflows with the print shop", page.evaluate(OVERFLOW), FITS)
    accessible(check, page, "print shop")
    finish(check, "shop", planner)


def conflict(browser, check, seed):
    """Odoo changes after the apply. The page says so and offers a revision."""
    admin, planner = User(browser, "admin"), User(browser, "planner")
    supervisor = User(browser, "supervisor")
    scenario = seed["scenario_id"]
    if planner.workspace(scenario)["scenario"]["state"] != "applied":
        apply_plan(planner, supervisor, scenario)
    planner.open(scenario)
    expect(planner.page.locator(".o_sr_notice")).to_contain_text("Applied. 3 operations")
    work = seed["work"]["103-P"]
    before = native(admin, seed)["103-P"]
    [free] = admin.call("mrp.workorder", "search_read", [["id", "=", work]], ["date_finished"])
    admin.call("mrp.workorder", "write", [work], {
        "date_start": free["date_finished"],
        "date_finished": free["date_finished"][:11] + "12:00:00"})
    planner.page.get_by_role("button", name="Refresh").click()
    notice = planner.page.locator(".o_sr_notice")
    expect(notice).to_contain_text("Applied, but the schedule in Odoo changed afterwards.")
    expect(notice).to_contain_text("Pack was rescheduled in Odoo.")
    check("a later change in Odoo is reported on the applied plan",
          native(admin, seed)["103-P"] != before)
    accessible(check, planner.page, "applied with a later conflict")
    planner.page.screenshot(path=OUT / "conflict.png")
    revise = planner.page.locator("button[name=revise]")
    check("the revision is now the primary action", "btn-primary" in revise.get_attribute("class"))
    revise.click()
    planner.page.locator(".o_sr_body[data-state=draft]").wait_for()
    check("the planner continues in a new revision",
          planner.page.locator(".o_sr_about").inner_text().find("Follows") > 0)
    finish(check, "conflict", planner, supervisor, admin)


def apply_plan(planner, supervisor, scenario):
    """The steps of the recovery journey over RPC, for a run of ``conflict`` alone."""
    planner.open(scenario)
    planner.compare()
    planner.choose(3)
    planner.page.locator("button[name=submit]").click()
    planner.page.locator(".o_sr_body[data-state=submitted]").wait_for()
    data = supervisor.workspace(scenario)
    [chosen] = [row for row in data["run"]["candidates"] if row["id"] == data["selected_candidate_id"]]
    supervisor.call(MODEL, "action_approve", [scenario], chosen["digest"])
    supervisor.call(MODEL, "action_apply", [scenario])
