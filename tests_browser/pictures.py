"""Images and the frames of the recording for the documentation. Not part of the checks.

Run ``python3 tools/stack.py browser ui pictures`` on a fresh ui database, so that
order names have no batch number. Results go to .local/ui/out/pictures.
"""
import base64
import json
import os
import re
from datetime import datetime, timedelta

from playwright.sync_api import expect

from extended import arabic
from journeys import COMPARISON
from support import OUT, SEARCH_MS, User, new_draft

SHOTS = OUT.parent / "pictures"
SIZE = {"width": 1280, "height": 860}
FILM = {"width": 1280, "height": 800}

# A headless browser draws no pointer, and a silent film needs one.
POINTER = """addEventListener('DOMContentLoaded', () => {
  const pointer = document.createElement('div');
  pointer.setAttribute('aria-hidden', 'true');
  pointer.style.cssText = 'position:fixed;z-index:99999;left:-40px;top:-40px;pointer-events:none';
  pointer.innerHTML = '<svg width="22" height="28" viewBox="0 0 22 28"><path d="M2 2v20l5.5-5 3.5 8 '
    + '3.5-1.5-3.5-8H18z" fill="#111" stroke="#fff" stroke-width="1.5"/></svg>';
  document.documentElement.append(pointer);
  addEventListener('mousemove', event => { pointer.style.left = event.clientX + 'px';
    pointer.style.top = event.clientY + 'px'; }, true); });"""


def pictures(browser, check, seed):
    SHOTS.mkdir(parents=True, exist_ok=True)
    shop = json.loads(os.environ["SR_SHOP"])
    sharp = {"viewport": SIZE, "device_scale_factor": 2}
    planner = User(browser, "planner", **sharp)
    page = planner.page

    # The notebook case.
    draft = new_draft(planner, seed, "Binding A stopped for a motor repair")
    planner.open(draft)
    planner.compare()
    page.set_viewport_size({"width": 1280, "height": 1130})
    page.screenshot(path=SHOTS / "compare.png")
    planner.choose(2)
    key = f"wo:{seed['work']['102-B']:08d}"
    page.locator(f".o_sr_bar[data-op='{key}'][data-version=proposed]").click()
    page.evaluate("document.activeElement.blur()")
    page.mouse.move(0, 0)
    page.locator(".o_sr_comparison").evaluate("element => element.scrollIntoView()")
    page.screenshot(path=SHOTS / "tradeoff.png")

    phone = User(browser, "planner", viewport={"width": 390, "height": 1500}, device_scale_factor=2)
    phone.open(draft)
    phone.page.locator(COMPARISON).wait_for()
    phone.page.screenshot(path=SHOTS / "mobile.png")
    phone.close()

    # The print shop with extra time, and the same case without it.
    page.set_viewport_size({"width": 1280, "height": 1500})
    extra = shop["scenarios"]["what_if_overtime"]
    planner.call("shift.rescue.scenario", "write", [extra], {"max_changes": 6})
    planner.open(extra)
    planner.compare()
    page.screenshot(path=SHOTS / "whatif.png")
    stops = shop["scenarios"]["two_stops"]
    planner.call("shift.rescue.scenario", "write", [stops], {"max_changes": 10})
    planner.open(stops)
    planner.compare()
    late_ones = [row["limit"] for row in planner.workspace(stops)["run"]["candidates"]
                 if row["kind"] == "search" and row["late_orders"]]
    if late_ones:  # Late orders and moved load tell more than a plan without any delay.
        planner.choose(max(late_ones))
    page.locator(".o_sr_outlook").scroll_into_view_if_needed()
    box = page.locator(".o_sr_outlook").bounding_box()
    page.screenshot(path=SHOTS / "load.png", clip={
        "x": 0, "y": box["y"], "width": 1280, "height": box["height"] + 16})

    # Arabic, for the same notebook draft.
    admin = User(browser, "admin")
    arabic(admin)
    [person] = admin.call("res.users", "search", [["login", "=", "planner"]])
    admin.call("res.users", "write", [person], {"lang": "ar_001"})
    try:
        reader = User(browser, "planner", viewport={"width": 1280, "height": 1130}, device_scale_factor=2)
        reader.open(draft)
        reader.page.locator(COMPARISON).wait_for()
        reader.page.screenshot(path=SHOTS / "arabic.png")
        reader.close()
    finally:
        admin.call("res.users", "write", [person], {"lang": "en_US"})
    film(browser, seed)
    # The film has moved these orders. Using up the first draft makes the seed add new ones.
    planner.open(seed["scenario_id"])
    planner.compare()
    page.locator("button[name=submit]").click()
    page.locator(".o_sr_body[data-state=submitted]").wait_for()
    check("pictures and recording were made", True)


class Film:
    """Sharp frames with their times. The host turns them into a small video."""

    def __init__(self):
        self.frames = []
        self.start = 0

    def watch(self, user):
        self.page = user.page
        self.session = user.context.new_cdp_session(user.page)
        self.session.on("Page.screencastFrame", self._frame)
        self.session.send("Page.startScreencast", {"format": "png", "everyNthFrame": 1})

    def _frame(self, event):
        self.frames.append((event["metadata"]["timestamp"], event["data"]))
        self.session.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})

    def pause(self, seconds=1.0):
        self.page.wait_for_timeout(1000 * seconds)

    def point(self, target, click=True):
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        x, y = box["x"] + min(box["width"] / 2, 60), box["y"] + box["height"] / 2
        self.page.mouse.move(x, y, steps=14)
        self.pause(.25)
        if click:
            self.page.mouse.click(x, y)

    def scroll(self, distance):
        """In small steps, so that the eye can follow."""
        for _step in range(16):
            self.page.locator(".o_sr_page").evaluate(
                "(element, by) => { element.scrollTop += by; }", distance / 16)
            self.pause(.03)

    def stop(self):
        self.session.send("Page.stopScreencast")

    def save(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        lines = []
        for index, (time, data) in enumerate(self.frames):
            (folder / f"{index:05d}.png").write_bytes(base64.b64decode(data))
            following = self.frames[index + 1][0] if index + 1 < len(self.frames) else time + 2
            # Waiting for a page to load is not worth watching.
            lines.append(f"file '{index:05d}.png'\nduration {min(following - time, 1.6):.3f}\n")
        (folder / "frames.txt").write_text("".join(lines))


def film(browser, seed):
    """Planner: from the native list to a proposal. Supervisor: approve, apply, look in Odoo."""
    reel = Film()
    planner = User(browser, "planner", viewport=FILM)
    planner.context.add_init_script(POINTER)
    page = planner.page
    page.goto("/odoo/action-mrp.mrp_workorder_todo")
    page.locator(".o_searchview_input").fill("NB/")
    page.locator(".o_searchview_autocomplete .o-dropdown-item", has_text="Manufacturing Order").click()
    page.locator(".o_searchview_facet", has_text="NB/").wait_for()
    rows = page.locator(".o_data_row").filter(has=page.locator(
        "td[name=product_id]", has_text=re.compile(r"^\s*Notebook 10[123]\s*$")))
    expect(rows).to_have_count(6)
    reel.watch(planner)
    reel.pause()
    for index in range(6):
        reel.point(rows.nth(index).locator(".o_list_record_selector input"))
    reel.point(page.locator(".o_cp_action_menus button", has_text="Actions"))
    reel.pause(.5)
    reel.point(page.locator(".o-dropdown-item", has_text="Plan a recovery"))
    page.locator(".o_sr_body").wait_for()
    scenario = int(re.search(r"\d+", page.locator(".o_sr_page h1").inner_text())[0])
    reel.pause()
    station = page.locator("#sr_station")
    expect(station.locator("option", has_text="Binding A")).to_have_count(1)
    reel.point(station, click=False)
    station.select_option(label="Binding A")
    [row] = planner.call("shift.rescue.scenario", "read", [seed["scenario_id"]],
                         ["outage_start", "outage_end"])
    for name in ("start", "end"):
        moment = datetime.fromisoformat(row[f"outage_{name}"]) + timedelta(hours=1)
        reel.point(page.locator(f"#sr_{name}"))
        page.locator(f"#sr_{name}").fill(moment.strftime("%m/%d/%Y %I:%M %p"))
        page.locator(f"#sr_{name}").press("Tab")
        reel.pause(.6)
    reel.point(page.locator("button[name=compare]"))
    page.locator(COMPARISON).wait_for(timeout=SEARCH_MS)
    reel.pause(2.2)
    reel.point(planner.option(2))
    reel.pause(1.8)
    reel.scroll(430)
    reel.pause(1.2)
    reel.point(page.locator(".o_sr_bar.o_sr_moved[data-version=proposed]").first)
    reel.pause(2)
    reel.scroll(-430)
    reel.point(planner.option(3))
    reel.pause(1.8)
    reel.scroll(430)
    reel.pause(2)
    reel.scroll(-430)
    reel.point(page.locator(".o_sr_decision input[type=text]"))
    page.keyboard.type("Binding A stopped for a motor repair", delay=35)
    reel.pause(.5)
    reel.point(page.locator("button[name=submit]"))
    page.locator(".o_sr_body[data-state=submitted]").wait_for()
    reel.pause(1.8)
    reel.stop()

    supervisor = User(browser, "supervisor", viewport=FILM)
    supervisor.context.add_init_script(POINTER)
    page = supervisor.page
    page.goto("/odoo/shift-rescue")
    page.locator(".o_data_row", has_text="Awaiting approval").first.wait_for()
    reel.watch(supervisor)
    reel.pause(1.2)
    reel.point(page.locator(".o_data_row", has_text=re.compile(rf"SR/0*{scenario}(?!\d)")).get_by_role(
        "button", name="Open comparison"))
    page.locator(COMPARISON).wait_for()
    reel.pause(1.5)
    reel.scroll(430)
    reel.pause(1.5)
    reel.scroll(-430)
    reel.point(page.locator("button[name=approve]"))
    page.locator("button[name=apply]").wait_for()
    reel.pause(1.4)
    reel.point(page.locator("button[name=apply]"))
    page.locator(".o_sr_body[data-state=applied]").wait_for()
    reel.pause(2)
    page.mouse.move(700, 400, steps=8)
    page.screenshot(path=SHOTS / "applied_small.png")
    reel.point(page.locator(f"tr[data-workorder='{seed['work']['102-B']}']").get_by_role(
        "link", name="Bind", exact=True))
    expect(page.locator(".o_form_view [name=workcenter_id] input")).to_have_value("Binding B")
    reel.pause(2.5)
    reel.stop()
    reel.save(SHOTS / "film")
    sharp = User(browser, "supervisor", viewport={"width": 1280, "height": 1130}, device_scale_factor=2)
    sharp.open(scenario)
    sharp.page.screenshot(path=SHOTS / "applied.png")


def late(browser, check, seed):
    """A plan that is out of date, on the next set of orders."""
    planner = User(browser, "planner")
    planner.open(seed["scenario_id"])
    planner.compare()
    planner.choose(3)
    planner.page.locator("button[name=submit]").click()
    planner.page.locator(".o_sr_body[data-state=submitted]").wait_for()
    supervisor = User(browser, "supervisor", viewport={"width": 1280, "height": 900},
                      device_scale_factor=2)
    supervisor.open(seed["scenario_id"])
    supervisor.page.locator("button[name=approve]").click()
    supervisor.page.locator("button[name=apply]").wait_for()
    User(browser, "operator").call("mrp.workorder", "button_start", [seed["work"]["101-B"]])
    supervisor.page.locator("button[name=apply]").click()
    supervisor.page.locator(".o_sr_body[data-state=stale]").wait_for()
    supervisor.page.mouse.move(0, 0)
    supervisor.page.screenshot(path=SHOTS / "stale.png")
    check("the picture of an outdated plan was made", True)
