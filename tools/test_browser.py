"""Optional Playwright test for the standalone demo. No external site is involved."""
from pathlib import Path
from playwright.sync_api import sync_playwright

demo = Path(__file__).resolve().parents[1] / "examples" / "ShiftRescue.html"


def check(page):
    page.goto(demo.as_uri())
    assert page.locator("#delay").inner_text().strip() == "60 min"
    assert "60 min late" in page.locator("#orders").inner_text()
    page.locator("#limits button").nth(2).click()
    assert page.locator("#delay").inner_text().strip() == "0 min"
    page.locator("#freeze").check()
    assert page.locator("#delay").inner_text().strip() == "60 min"
    for outage in ("0", "30", "60", "90", "120"):
        page.select_option("#outage", outage)
        for locked in (True, False):
            page.locator("#freeze").set_checked(locked)
            for i in range(4):
                page.locator("#limits button").nth(i).click()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert page.locator("#orders tr").count() == 3
                assert page.locator("button[aria-pressed=true]").count() == 1
                state = page.locator("#state").inner_text()
                if outage == "0":
                    assert state == "All on time"
                elif i == 0:
                    assert state == "No feasible plan"
                elif i == 1 or locked:
                    assert state == "1 late"
                else:
                    assert state == "All on time"
    page.locator("#reset").click()
    assert page.locator("#delay").inner_text().strip() == "60 min"


if __name__ == "__main__":
    with sync_playwright() as driver:
        browser = driver.chromium.launch()
        errors = []
        for width in (1366, 390):
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.on("pageerror", lambda error: errors.append(str(error)))
            check(page)
            page.close()
        browser.close()
        assert not errors, errors
        print("PASS, 40 scenarios at two viewport widths")
