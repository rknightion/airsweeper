"""Exercise the shipped browser view with synthetic HTTP responses.

Run with uv run --with playwright python tools/check_conversations.py after
installing Chromium with Playwright.
"""

import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/airsweeper/web/static"
PART = {"utc": "2025-01-01T00:00:00Z", "hz": 440000000, "mode": "dmr", "playable": True}
ITEM = {"id": "a" * 64, "start": PART["utc"], "end": PART["utc"], "parts": [PART], "messages": []}


def check(page):
    def serve(route):
        name = route.request.url.split("/", 3)[3].split("?")[0]
        if name == "api/conversations":
            route.fulfill(json={"items": [ITEM], "more": False})
        elif name.endswith(".mp3"):
            route.fulfill(status=409 if len(audio) == 0 else 503, body=json.dumps({}))
            audio.append(name)
        elif name.startswith("api/"):
            route.fulfill(json={"parts": [], "countries": []})
        else:
            route.fulfill(path=STATIC / (name or "index.html"))

    audio = []
    page.route("**/*", serve)
    page.goto("http://localhost/#/conversations")
    page.locator("audio").evaluate("a => a.load()")
    page.get_by_role("button", name="Retry audio").click(timeout=2000)
    expect(page.get_by_role("button", name="Retry audio")).to_be_visible()
    assert len(audio) >= 2


if __name__ == "__main__":
    with sync_playwright() as api:
        browser = api.chromium.launch()
        check(browser.new_page())
        browser.close()
