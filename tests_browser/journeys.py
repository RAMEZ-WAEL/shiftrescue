"""The journeys behind release requirement S09. Each one can run on its own."""
import re

from playwright.sync_api import expect

from support import (OUT, SEARCH_MS, WIDE, RpcError, User, bars, native, new_draft, pdf_text,
                     server_bars, slots)

ORIGINAL = {
    "101-B": ("a", "08:00", "09:00"), "101-P": ("pack", "09:00", "09:30"),
    "102-B": ("a", "09:00", "10:00"), "102-P": ("pack", "10:00", "10:30"),
    "103-B": ("b", "09:00", "10:00"), "103-P": ("pack", "10:30", "11:00"),
}
RECOVERED = {**ORIGINAL, "102-B": ("b", "09:00", "10:00"), "103-B": ("b", "10:00", "11:00"),
             "103-P": ("pack", "11:00", "11:30")}
COMPARISON = ".o_sr_comparison"
REPORT = "/report/pdf/shift_rescue.report_handover"


def propose(planner, scenario, limit=3):
    """Compare on the page, choose a limit and propose it."""
    planner.open(scenario)
    planner.compare()
    planner.choose(limit)
    planner.page.locator("button[name=submit]").click()
    planner.page.locator(".o_sr_body[data-state=submitted]").wait_for()


def recovery(browser, check, seed):
    """Planner compares and proposes, supervisor approves and applies, Odoo shows it."""
    admin = User(browser, "admin")
    before = native(admin, seed)
    check.equal("the six native work orders start on the reference slots",
                slots(before, seed), ORIGINAL)
    planner = User(browser, "planner", record_video_dir=str(OUT / "video"),
                   record_video_size={"width": 864, "height": 600})
    page, scenario = planner.page, seed["scenario_id"]

    def beat():
        """Pacing for the recording only. Nothing below relies on it."""
        page.wait_for_timeout(400)

    # From the native list.
    suffix = f"-{seed['batch']}" if seed["batch"] > 1 else ""
    page.goto("/odoo/action-mrp.mrp_workorder_todo")
    page.locator(".o_data_row").first.wait_for()
    if suffix:
        page.locator(".o_searchview_input").fill(suffix)
        page.locator(".o_searchview_autocomplete .o-dropdown-item", has_text="Manufacturing Order").click()
        page.locator(".o_searchview_facet", has_text=suffix).wait_for()
    rows = page.locator(".o_data_row").filter(has=page.locator(
        "td[name=product_id]", has_text=re.compile(rf"^\s*Notebook 10[123]{suffix}\s*$")))
    expect(rows).to_have_count(6)
    for index in range(6):
        rows.nth(index).locator(".o_list_record_selector input").check()
    beat()
    page.locator(".o_cp_action_menus button", has_text="Actions").click()
    page.locator(".o-dropdown-item", has_text="Plan a recovery").click()
    page.locator(".o_sr_body").wait_for()
    listed = page.locator("tr[data-workorder]").evaluate_all(
        "rows => rows.map(row => Number(row.dataset.workorder))")
    check.equal("Plan a recovery carries the six selected work orders into the workspace",
                sorted(listed), sorted(seed["work"].values()))
    beat()

    # The seeded incident. Saved inputs from an interrupted run are set back first.
    planner.call("shift.rescue.scenario", "write", [scenario], {
        "max_changes": 4, "workcenter_id": seed["centers"]["a"], "line_ids": [
            [1, line["id"], {"locked": line["workorder_id"] in (
                seed["work"]["101-B"], seed["work"]["101-P"])}]
            for line in planner.workspace(scenario)["lines"]]})
    planner.open(scenario)
    planner.compare()
    beat()
    data = planner.workspace(scenario)
    check.equal("the default is the smallest limit with every order on time",
                page.locator("input[type=radio]:checked").get_attribute("data-limit"), "3")
    check.equal("the first view answers the planner's question",
                page.locator(".o_sr_answer").inner_text(),
                "3 operations have to move to keep all 3 orders on time.")
    check.equal("three changes leave no order late",
                [planner.fact(name) for name in ("orders", "minutes", "changes")],
                ["0 of 3", "0", "3 of 6"])
    check.equal("bars for three changes equal the server slots", bars(page), server_bars(data, 3))
    expect(planner.option(1).locator("..")).to_contain_text("No plan exists")
    page.screenshot(path=OUT / "compare.png")
    page.reload()
    page.locator(COMPARISON).wait_for()
    check("a page reload keeps the comparison open",
          planner.option(3).is_checked() and seed["scenario"] in page.title(), page.title())
    planner.choose(2)
    check.equal("two changes leave one order 60 minutes late",
                [planner.fact(name) for name in ("orders", "minutes", "changes")],
                ["1 of 3", "60", "2 of 6"])
    check.equal("bars for two changes equal the server slots", bars(page), server_bars(data, 2))
    check("the next trade-off names the extra change",
          "One more change brings late orders from 1 to 0" in planner.fact("next"))
    page.screenshot(path=OUT / "tradeoff.png")
    beat()
    key = f"wo:{seed['work']['102-B']:08d}"
    page.locator(f".o_sr_bar[data-op='{key}'][data-version=proposed]").press("Enter")
    expect(page.locator(f"tr[data-row='{key}']")).to_have_class(re.compile("o_sr_selected"))
    expect(page.locator(".o_sr_detail")).to_contain_text("Its original slot falls in the outage")
    check("Enter on a bar shows its row and reason", True)
    beat()

    # Lock and unlock order 103.
    def lock_103(value):
        for step in ("B", "P"):
            page.locator(f"tr[data-workorder='{seed['work'][f'103-{step}']}'] input").set_checked(value)

    lock_103(True)
    expect(page.get_by_text("The inputs changed.")).to_be_visible()
    expect(page.locator("button[name=submit]")).to_have_count(0)
    check("edited inputs block the proposal until the next comparison", True)
    planner.compare()
    results = page.locator("[data-kind=search]:not(:disabled)").evaluate_all(
        "inputs => inputs.map(i => i.closest('label').querySelector('.o_sr_option_result').innerText)")
    check("with 103 locked no change limit is on time",
          len(results) == 5 and not any(text.startswith("0 late") for text in results), results)
    beat()
    lock_103(False)
    planner.compare()
    check.equal("unlocking 103 brings the on-time plan back", planner.fact("orders"), "0 of 3")
    check.equal("comparing changed no native work order", native(admin, seed), before)

    # Propose, then review as someone else.
    page.locator("button[name=submit]").click()
    page.locator(".o_sr_body[data-state=submitted]").wait_for()
    check("the planner cannot approve",
          page.locator("button[name=approve], button[name=apply]").count() == 0
          and page.get_by_text("A supervisor decides next.").first.is_visible())
    beat()
    page.goto("/web/session/logout")
    page.locator("input[name=login]").fill("supervisor")
    planner.login = "supervisor"
    planner.authenticate()
    planner.open(scenario)
    planner.choose(2)
    expect(page.locator("button[name=approve]")).to_have_count(0)
    check("a reviewer looking at another option cannot approve it", True)
    page.locator("button[name=show_proposal]").click()
    beat()
    page.locator("button[name=approve]").click()
    page.locator("button[name=apply]").wait_for()
    check.equal("approval alone changed no native work order", native(admin, seed), before)
    beat()
    page.locator("button[name=apply]").click()
    page.locator(".o_sr_body[data-state=applied]").wait_for()
    expect(page.locator(".o_sr_notice")).to_contain_text("3 operations have new slots in Odoo")
    page.screenshot(path=OUT / "applied.png")
    beat()
    after = native(admin, seed)
    check.equal("Odoo stores the approved slots", slots(after, seed), RECOVERED)
    answer = planner.call("shift.rescue.scenario", "action_apply", [scenario])
    check("a repeated apply reports the first result",
          answer["status"] == "applied" and answer["repeated"] is True, answer)
    check.equal("a repeated apply changes nothing", native(admin, seed), after)

    # Native navigation.
    row = page.locator(f"tr[data-workorder='{seed['work']['102-B']}']")
    row.get_by_role("link", name="Bind", exact=True).click()
    expect(page.locator(".o_form_view [name=workcenter_id] input")).to_have_value("Binding B")
    page.wait_for_url(f"**/mrp.workorder/{seed['work']['102-B']}")
    check("the operation link opens the native work order", True)
    beat()
    page.go_back()
    page.locator(COMPARISON).wait_for()
    page.locator(f"tr[data-workorder='{seed['work']['102-B']}']").get_by_role(
        "link", name="NB/102").click()
    page.wait_for_url(f"**/mrp.production/{seed['orders']['102']}")
    expect(page.locator(".o_form_view .o_field_widget[name=name]").first).to_contain_text(f"NB/102{suffix}")
    check("the order link opens the native manufacturing order", True)
    beat()

    video = page.video
    # The printed handover of the applied plan, through the button. Not in the recording.
    supervisor = User(browser, "supervisor")
    supervisor.open(scenario)
    with supervisor.page.expect_download() as download:
        supervisor.page.get_by_role("button", name="Print handover").click()
    path = OUT / "handover.pdf"
    download.value.save_as(path)
    text = pdf_text(path.read_bytes())
    missing = [part for part in (
        "Applied to Odoo.", seed["scenario"], "Pat Planner", "Sam Supervisor", "Europe/Brussels",
        "3 of 6 operations changed", "0 of 3 orders late", "Changed: Binding B, 10:00 to 11:00")
        if part.replace(" ", "") not in text]
    check("the button downloads the applied handover", not missing, f"missing {missing}")
    finish(check, "recovery", planner, supervisor, admin)
    video.save_as(OUT / "recovery.webm")


def stale(browser, check, seed):
    """Work starts after the approval, so apply refuses and moves nothing."""
    admin = User(browser, "admin")
    planner, supervisor = User(browser, "planner"), User(browser, "supervisor")
    operator = User(browser, "operator")
    scenario, page = seed["scenario_id"], supervisor.page
    propose(planner, scenario)
    supervisor.open(scenario)
    page.locator("button[name=approve]").click()
    page.locator("button[name=apply]").wait_for()
    operator.call("mrp.workorder", "button_start", [seed["work"]["101-B"]])
    before = native(admin, seed)
    check.equal("the operator started 101", before["101-B"]["state"], "progress")
    page.locator("button[name=apply]").click()
    page.locator(".o_sr_body[data-state=stale]").wait_for()
    notice = page.locator(".o_sr_notice")
    expect(notice).to_contain_text("Not applied.")
    reason = re.compile(rf"NB/101(-{seed['batch']})? - Bind has started")
    expect(notice.locator("li").filter(has_text=reason).first).to_be_visible()
    expect(notice).to_contain_text("Nothing was changed in Odoo.")
    check("the refusal says what changed", True)
    page.screenshot(path=OUT / "stale.png")
    check.equal("the refused apply moved no work order", native(admin, seed), before)
    page.reload()
    expect(page.locator(".o_sr_notice")).to_contain_text(reason)
    check("the reason is still there after a reload", True)
    planner.open(scenario)
    planner.page.locator("button[name=revise]").click()
    planner.page.locator(f".o_sr_header:has-text('Follows {seed['scenario']}')").wait_for()
    check("the planner starts a new revision",
          planner.page.locator(".o_sr_body").get_attribute("data-state") == "draft")
    planner.compare()
    rows = planner.page.locator("tr[data-row]")
    check.equal("the revision leaves out the started order", rows.count(), 4)
    expect(planner.page.locator(".o_sr_body")).to_contain_text(
        "3 operations have to move to keep all 2 orders on time")
    check("the revision still finds the on-time plan", True)
    finish(check, "stale", admin, planner, supervisor, operator)


def access(browser, check, seed):
    """Viewers read, ordinary manufacturing users see nothing."""
    planner = User(browser, "planner")
    viewer, operator = User(browser, "viewer"), User(browser, "operator")
    scenario = new_draft(planner, seed, "Access check")
    propose(planner, scenario, limit=2)

    viewer.open(scenario)
    page = viewer.page
    controls = page.locator(
        ".o_sr_page :is(button[name], input[type=checkbox], input[type=text], select, table a)")
    check.equal("the viewer has no action, input or native link", controls.count(), 0)
    check("the viewer sees all six operations", page.locator("tr[data-row]").count() == 6)
    page.get_by_role("button", name="Print handover").wait_for()

    menus = operator.context.request.get("/web/webclient/load_menus").json()
    names = [menu["name"] for menu in menus.values()]
    check("the operator has Manufacturing but no ShiftRescue menu",
          "Manufacturing" in names and "ShiftRescue" not in names, names)
    try:
        operator.workspace(scenario)
        kind = "allowed"
    except RpcError as error:
        kind = error.kind
    check.equal("the operator's direct read is refused", kind, "AccessError")
    operator.page.goto(f"/odoo/{scenario}/action-shift_rescue.workspace")
    expect(operator.page.get_by_role("alert")).to_contain_text("You cannot open this recovery")
    check("the operator's direct link explains the refusal",
          operator.page.locator(".o_sr_body").count() == 0)

    allowed = viewer.context.request.get(f"{REPORT}/{scenario}")
    text = pdf_text(allowed.body())
    missing = [part for part in ("Not applied.", "Awaiting approval", "Pat Planner",
                                 "1 of 3 orders late", "60 minutes late", "60 min late")
               if part.replace(" ", "") not in text]
    check("the viewer's PDF says that the plan is not applied", not missing, f"missing {missing}")
    denied = operator.context.request.get(f"{REPORT}/{scenario}")
    check("the operator gets no PDF",
          denied.status == 403 and b"%PDF" not in denied.body(), denied.status)
    finish(check, "access", planner, viewer, operator)


def ordering(browser, check, seed):
    """A slow old answer never replaces a newer comparison or choice."""
    planner = User(browser, "planner")
    scenario = new_draft(planner, seed, "Slow answers")
    page = planner.page
    planner.open(scenario)
    planner.compare()
    held = []

    def hold_first(route):
        """Take the server's current answer now, deliver it much later."""
        if held:
            route.continue_()
        else:
            held.append((route, route.fetch()))

    def release():
        route, response = held.pop()
        with page.expect_response(lambda r: "get_workspace" in r.url and r.request == route.request):
            route.fulfill(response=response)
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")

    page.route("**/get_workspace", hold_first)
    old = page.locator(".o_sr_body").get_attribute("data-run")
    page.get_by_role("button", name="Refresh").click()
    for step in ("B", "P"):
        page.locator(f"tr[data-workorder='{seed['work'][f'103-{step}']}'] input").check()
    planner.compare()
    new = page.locator(".o_sr_body").get_attribute("data-run")
    check("the old answer was held back while a new search finished",
          len(held) == 1 and int(new) > int(old), (old, new))
    planner.choose(1)
    expect(page.locator(".o_sr_gap")).to_contain_text("No working plan exists within this limit.")
    shown = page.locator(COMPARISON).inner_text()
    release()
    check("the late answer changes neither the comparison nor the choice",
          page.locator(".o_sr_body").get_attribute("data-run") == new
          and planner.option(1).is_checked()
          and page.locator(COMPARISON).inner_text() == shown,
          (new, page.locator(COMPARISON).inner_text(), shown))

    # The same while polling: the first poll hangs, later polls finish the search.
    page.unroute("**/get_workspace")
    page.locator("button[name=compare]").click()
    page.locator(".o_sr_searching").wait_for()
    page.route("**/get_workspace", hold_first)
    page.locator(f".o_sr_body:not([data-run='{new}'])[data-state=simulated]").wait_for(timeout=SEARCH_MS)
    check.equal("one slow poll does not stall the search", len(held), 1)
    release()
    check("a late poll does not bring the search message back",
          page.locator(".o_sr_searching").count() == 0 and page.locator(COMPARISON).is_visible())

    # Two quick clicks send one request.
    page.unroute("**/get_workspace")
    sent = []
    page.on("request", lambda request: "action_submit" in request.url and sent.append(request.url))
    planner.choose(2)
    page.locator("button[name=submit]").dblclick()
    page.locator(".o_sr_body[data-state=submitted]").wait_for()
    check.equal("a double click proposes once", len(sent), 1)
    finish(check, "ordering", planner)


CONTRAST = """() => {
  const parse = text => { const n = text.match(/[\\d.]+/g).map(Number);
    return [n[0], n[1], n[2], n[3] ?? 1]; };
  const over = (a, b) => [0, 1, 2].map(i => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
  const lum = c => { const v = c.slice(0, 3).map(x => { x /= 255;
    return x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4; });
    return .2126*v[0] + .7152*v[1] + .0722*v[2]; };
  const ground = element => { const layers = [];
    for (let e = element; e; e = e.parentElement) { const c = parse(getComputedStyle(e).backgroundColor);
      if (c[3]) layers.push(c); if (c[3] === 1) break; }
    return layers.reverse().reduce((base, c) => over(c, base), [255, 255, 255, 1]); };
  const bad = [];
  for (const e of document.querySelectorAll('.o_sr_page *')) {
    const own = [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim());
    if (!own || !e.checkVisibility() || e.closest('.visually-hidden, :disabled, option')) continue;
    const base = ground(e), ink = over(parse(getComputedStyle(e).color), base);
    const [x, y] = [lum(ink), lum(base)].sort((a, b) => b - a);
    const ratio = (x + .05) / (y + .05);
    if (ratio < 4.5) bad.push([e.textContent.trim().slice(0, 40), ratio.toFixed(2)]);
  }
  return bad; }"""

UNNAMED = """() => [...document.querySelectorAll('.o_sr_page :is(a, button, input, select, summary)')]
  .filter(e => e.checkVisibility() && !(e.ariaLabel || [...(e.labels || [])].some(l => l.innerText.trim())
    || (e.tagName !== 'INPUT' && e.tagName !== 'SELECT' && e.innerText.trim())))
  .map(e => e.outerHTML.slice(0, 120))"""

SMALL = """() => [...document.querySelectorAll('.o_sr_page :is(a, button, input, select, summary)')]
  .filter(e => e.checkVisibility()).map(e => [(e.closest('label') || e), e])
  .map(([box, e]) => [box.getBoundingClientRect(), e])
  .filter(([box]) => box.height < 24 || box.width < 24)
  .map(([box, e]) => [e.outerHTML.slice(0, 80), Math.round(box.width), Math.round(box.height)])"""

OVERFLOW = """() => { const page = document.querySelector('.o_sr_page');
  const wide = [...page.querySelectorAll('.o_sr_body *')].filter(e => e.checkVisibility()
    && !e.closest('.o_sr_timeline, .visually-hidden, thead')
    && e.getBoundingClientRect().right > innerWidth + 1);
  return { page: document.documentElement.scrollWidth - innerWidth, body: page.scrollWidth - page.clientWidth,
           wide: wide.slice(0, 5).map(e => e.outerHTML.slice(0, 100)) }; }"""


def layout(browser, check, seed):
    """Narrow screens, keyboard only, names, targets, focus and contrast."""
    planner = User(browser, "planner", viewport={"width": 390, "height": 844})
    page = planner.page
    scenario = new_draft(planner, seed, "Narrow screen and keyboard")
    planner.open(scenario)
    planner.compare()
    fits = {"page": 0, "body": 0, "wide": []}
    check.equal("nothing overflows at 390 px", page.evaluate(OVERFLOW), fits)
    check("at 390 px the operations replace the timeline",
          page.locator("tr[data-row]").count() == 6 and page.locator("tr[data-row]").first.is_visible()
          and not page.locator(".o_sr_timeline").is_visible())
    for name in ("submit", "compare"):
        button = page.locator(f"button[name={name}]")
        button.scroll_into_view_if_needed()
        box = button.bounding_box()
        check(f"at 390 px the {name} button is on screen",
              box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["height"] >= 40, box)
    page.screenshot(path=OUT / "narrow.png")
    check.equal("no small target at 390 px", page.evaluate(SMALL), [])

    page.set_viewport_size({"width": 820, "height": 900})
    page.locator(".o_sr_timeline").wait_for()
    check.equal("nothing overflows at 820 px", page.evaluate(OVERFLOW), fits)
    page.set_viewport_size(WIDE)
    check.equal("every control has a name", page.evaluate(UNNAMED), [])
    check.equal("no small target at 1440 px", page.evaluate(SMALL), [])
    planner.choose(2)
    page.locator(".o_sr_bar[data-version=proposed]").last.click()
    check.equal("text contrast is at least 4.5", page.evaluate(CONTRAST), [])
    check.equal("one primary action at a time",
                page.locator(".o_sr_page .btn-primary:visible").count(), 1)

    # Invalid input stays on the page, next to the inputs.
    before = page.locator("#sr_end").input_value()
    page.locator("#sr_end").fill(page.locator("#sr_start").input_value())
    page.locator("#sr_end").press("Tab")
    page.locator("button[name=compare]").click()
    expect(page.locator(".o_sr_inputs [role=alert]")).to_contain_text("The outage must end after it starts.")
    check("the server's message appears beside the inputs",
          page.locator(".o_sr_body").get_attribute("data-state") == "simulated"
          and page.locator(".modal").count() == 0)
    page.get_by_role("button", name="Undo edits").click()
    expect(page.locator("#sr_end")).to_have_value(before)
    check("undo restores the saved input", True)

    # Keyboard only from here.
    planner.choose(3)
    page.keyboard.press("ArrowLeft")
    planner.shows(2)
    check("the arrow keys choose a limit",
          planner.option(2).is_checked() and planner.fact("changes") == "2 of 6")
    expect(page.locator("[role=status][aria-live=polite]").first).to_contain_text("1 order late by 60 min")
    check("the choice is announced", True)
    invisible = []
    for _press in range(12):
        page.keyboard.press("Shift+Tab")
        focus = page.evaluate("""() => { const e = document.activeElement, s = getComputedStyle(e);
            return { name: e.name || e.id || e.innerText, inside: !!e.closest('.o_sr_page'),
                     visible: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2 }; }""")
        if focus["inside"] and not focus["visible"]:
            invisible.append(focus["name"])
        if focus["name"] == "submit":
            break
    check("the keyboard reaches the proposal with a visible focus",
          focus["name"] == "submit" and not invisible, (focus, invisible))
    page.keyboard.press("Enter")
    page.locator(".o_sr_body[data-state=submitted]").wait_for()
    chosen = planner.workspace(scenario)
    option = next(c for c in chosen["run"]["candidates"] if c["id"] == chosen["selected_candidate_id"])
    check.equal("the keyboard proposal is the chosen limit", option["limit"], 2)
    check.equal("focus stays on the page after the button is gone",
                page.evaluate("document.activeElement.tagName"), "H1")

    # Reject needs a note, and the planner reads it.
    supervisor = User(browser, "supervisor", viewport={"width": 390, "height": 844})
    supervisor.open(scenario)
    supervisor.page.locator("button[name=start_reject]").click()
    supervisor.page.locator("button[name=reject]").click()
    expect(supervisor.page.locator(".o_sr_decision [role=alert]")).to_contain_text("Write a short reason")
    supervisor.page.get_by_label("What should the planner change?").fill("Keep order 103 in place")
    supervisor.page.locator("button[name=reject]").click()
    supervisor.page.locator(".o_sr_body[data-state=rejected]").wait_for()
    expect(supervisor.page.locator(".o_sr_notice")).to_contain_text("Keep order 103 in place")
    check("a rejection needs a reason and shows it", True)
    check.equal("nothing overflows after the review at 390 px",
                supervisor.page.evaluate(OVERFLOW), fits)
    finish(check, "layout", planner, supervisor)


def finish(check, name, *users):
    errors = [f"{user.login}: {error}" for user in users for error in user.errors]
    check.equal(f"no browser error in {name}", errors, [])
    for user in users:
        user.close()


# The second group needs new orders, because the first one moves its own.
GROUPS = {"open": (access, ordering, layout, recovery), "stale": (stale,)}
