import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

root = Path(__file__).resolve().parents[1]
api = os.environ.get("DASHBOARD_API", "http://localhost:8000")
evidence = root / "person6" / "ci-evidence"
evidence.mkdir(parents=True, exist_ok=True)

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1200, "height": 900})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    # Run the complete interactive walkthrough and capture its real browser view.
    page.goto((root / "person6/Banking_Transfer_Interactive_Report.html").as_uri())
    expect(page.locator("#cap")).to_contain_text("Successful transfer")
    expect(page.locator("#count")).to_contain_text("1/")
    expect(page.locator("#rolesgrid .rolecard")).to_have_count(6)
    page.screenshot(path=str(evidence / "interactive-report-overview.png"), full_page=True)

    page.locator("#next").click()
    expect(page.locator("#cap")).to_contain_text("BEGIN")
    page.locator('#pick button[data-id="replay"]').click()
    page.locator("#prev").click()
    expect(page.locator("#cap")).to_contain_text("Same request sent again")

    # The current report opens a contributor card, then exposes that person's source files.
    page.locator('#rolesgrid [data-person="6"]').click()
    expect(page.locator("#person-detail")).to_be_visible()
    expect(page.locator("#person-detail")).to_contain_text("Integration and distribution validation")
    person6_file = page.locator('#person-detail button[data-person-file="person6/distribution_lab.py"]')
    expect(person6_file).to_be_visible()
    person6_file.click()
    expect(page.locator("#fname2")).to_have_text("person6/distribution_lab.py")
    expect(page.locator("#src2")).to_contain_text("def snapshot")
    expect(page.locator("#currentresults")).to_contain_text("5,340")
    page.screenshot(path=str(evidence / "person6-focused-code.png"), full_page=True)
    assert not errors, errors

    if os.getenv("TEST_LIVE_DASHBOARD") == "1":
        page.goto(api + "/dashboard")
        expect(page.locator("#sample")).to_contain_text("Sample:", timeout=30000)
        expect(page.locator("#error")).to_have_text("")
        expect(page.locator("#nodes .node")).to_have_count(3)
        expect(page.locator("#ranges tr")).to_have_count(4)
        page.screenshot(path=str(evidence / "live-dashboard.png"), full_page=True)
        assert not errors, errors

    browser.close()
