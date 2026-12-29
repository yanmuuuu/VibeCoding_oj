"""Playwright smoke test for the isolated seed database, via SSH forwarding."""
import uuid
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:18081"
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome")
    page = browser.new_page(viewport={"width": 390, "height": 844})
    page.set_default_timeout(12000)
    page.on("pageerror", lambda exc: print("browser:", exc))
    credentials = dict(username="check" + uuid.uuid4().hex[:9], password="local12345")
    for action in ("register", "login"):
        response = page.request.post(BASE + "/api/" + action, data=credentials)
        assert response.ok, response.status
    page.goto(BASE + "/#/sets", wait_until="domcontentloaded")
    page.click("#new-set")
    page.fill(".set-form [name=title]", "周末练习")
    page.check('.set-options input[value="1"]')
    page.click(".set-form .btn-primary")
    page.wait_for_selector("#edit-set")
    assert "周末练习" in page.inner_text("h2")
    page.click("#edit-set")
    page.fill(".set-form [name=title]", "复习")
    page.check('.set-options input[value="2"]')
    page.click(".set-form .btn-primary")
    page.wait_for_selector(".set-form", state="detached")
    assert page.locator("tr.clickable").count() == 2
    print("Set UI OK")
    browser.close()
