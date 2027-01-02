"""Keyboard focus clears the viewer's sticky headers and fixed bars."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import Locator, Page, expect

from tests.viewer.data import Recording
from tests.viewer.data.sweep import PAGER, SNAPSHOT
from tests.viewer.data.sweep import fill as fill_sweep
from tools.viewer.check_calls import keys, load
from tools.viewer.check_edits import activate
from tools.viewer.check_player import tone, until
from tools.viewer.check_search import prepare, settled, visit
from tools.viewer.run import Viewer

EDITS = True
SOUND = True

# Hit test as well as checking the entire height: another box can paint over an in-viewport node.
READ = """(node, cover) => {
  const {left, right, top, bottom} = node.getBoundingClientRect();
  const hit = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
  const bar = document.querySelector(cover).getBoundingClientRect();
  return {top, bottom, coverTop: bar.top, coverBottom: bar.bottom,
    hit: node.contains(hit), focus: node === document.activeElement};
}"""
PARK = """(node, [cover, scroller]) => {
  const bar = document.querySelector(cover);
  const box = scroller ? document.querySelector(scroller) : window;
  // Measure again once the header has stuck.
  for (let i = 0; i < 2; i++) {
    box.scrollBy(0, node.getBoundingClientRect().bottom - bar.getBoundingClientRect().bottom + 2);
  }
}"""
STACK = """() => {
  const [exports, player, nav] = ['exports', 'player', 'bottom']
    .map(id => document.getElementById(id));
  const [cards, bar, bottom] = [exports, player, nav].map(node => node.getBoundingClientRect());
  const fit = (r) => r.left >= 0 && r.right <= innerWidth && r.left < r.right &&
    r.top >= 0 && r.bottom <= innerHeight && r.top < r.bottom;
  return {exportBottom: cards.bottom, playerTop: bar.top, playerBottom: bar.bottom,
    playerHeight: bar.height, navTop: bottom.top, fit: [cards, bar, bottom].every(fit)};
}"""
FIRST_MOBILE_LAYOUT = f"""width => {{
  const read = {READ};
  const stack = {STACK};
  const resized = () => {{
    if (innerWidth !== width) return;
    removeEventListener('resize', resized);
    // This frame's layout, before any ResizeObserver callbacks. Keep the sample even if
    // a later frame fixes the overlap before Playwright can inspect it.
    requestAnimationFrame(() => {{
      const target = document.activeElement;
      target.scrollIntoView({{block: 'end'}});
      window.firstDockLayout = {{stack: stack(), footer: read(target, '#exports'),
        player: read(document.querySelector('#player-play'), '#exports')}};
    }});
  }};
  addEventListener('resize', resized);
}}"""


def park(target: Locator, cover: str, *, scroller: str | None = None) -> None:
    # Put the target inside the sticky area, as it can be after someone has scrolled ahead.
    target.evaluate(PARK, [cover, scroller])
    place = target.evaluate(READ, cover)
    middle = (place["top"] + place["bottom"]) / 2
    assert place["coverTop"] <= middle <= place["coverBottom"] and not place["hit"], place


def clear(target: Locator, cover: str, problems: list[str], name: str, *, top: bool = True) -> None:
    place = target.evaluate(READ, cover)
    assert place["focus"], f"{name}: did not reach the intended control"
    apart = (
        place["top"] >= place["coverBottom"] - 1
        if top
        else place["bottom"] <= place["coverTop"] + 1
    )
    if not (place["hit"] and apart):
        problems.append(f"{name}: focus obscured: {place}")


def shot(page: Page, viewer: Viewer, mode: str, name: str) -> None:
    if folder := os.getenv("CLEARVIEW_SHOTS"):
        where = Path(folder)
        where.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=where / f"{viewer.theme}-{mode}-{name}.png")


def search(page: Page, viewer: Viewer, call: str, problems: list[str], mode: str) -> None:
    page.set_viewport_size({"width": 1280, "height": 800})
    # Unknown rows before this call give the test room to scroll the results bar into place.
    visit(page, viewer, "#/search?sort=newest")
    settled(page)
    bar = ".results .rbar"
    row = f'.results .rows .row[data-key="{call}"]'
    previous = page.locator(row)
    box = previous.locator(".pick input")
    play = previous.get_by_role("button", name=re.compile("^Play"))
    viewer.tab_to(page, page.locator(f"{row} + .row .pick input"), most=150)
    park(play, bar)
    page.keyboard.press("Shift+Tab")
    clear(play, bar, problems, "Search previous row Play button")
    page.keyboard.press("Shift+Tab")  # the row's open button
    park(box, bar)
    page.keyboard.press("Shift+Tab")
    clear(box, bar, problems, "Search previous checkbox")
    # Explicitly bringing a focused checkbox to the top follows the same geometry.
    box.evaluate("node => node.scrollIntoView({block: 'start'})")
    clear(box, bar, problems, "Search checkbox scroll to start")
    shot(page, viewer, mode, "search")


def docks(page: Page, viewer: Viewer, call: str, problems: list[str], *, keys_only: bool) -> None:
    # Past every conversation row and its inline name control.
    press = activate(page, viewer, keys_only, most=400)
    mode = "keys" if keys_only else "pointer"
    page.set_viewport_size({"width": 700, "height": 800})
    visit(page, viewer, "#/search?type=pocsag&check=failed")
    settled(page)
    exports = page.get_by_role("region", name="Exports")
    for i in range(1, 3):
        press(page.get_by_role("button", name="Export 15 matches"))
        press(page.get_by_role("dialog").get_by_role("button", name="Export", exact=True))
        expect(exports.get_by_role("button", name="Download")).to_have_count(i, timeout=20_000)

    # Queue a single invented analogue call, without playing it.
    assert viewer.audio
    tone(viewer.audio / "ex-clearview.mp3", 1)
    page.goto(viewer.url + f"#/calls?item={call}")
    panel = page.get_by_role("complementary", name="Details")
    press(panel.get_by_role("button", name="Add to queue", exact=True))
    expect(page.get_by_role("region", name="Player")).to_be_visible()
    expect(page.locator("#toast")).to_be_hidden(timeout=15_000)
    layout = page.evaluate(STACK)
    if layout["exportBottom"] > layout["playerTop"]:
        problems.append(f"Desktop export overlaps player: {layout}")

    # The browser's end alignment must account for the bars, not just append blank page space.
    page.goto(viewer.url + "#/search")
    settled(page)
    more = page.get_by_role("button", name="Show more", exact=True)
    viewer.tab_to(page, more, most=250)
    clear(more, "#exports", problems, "Desktop footer tab", top=False)
    more.evaluate("node => node.scrollIntoView({block: 'end'})")
    clear(more, "#exports", problems, "Desktop footer scroll to end", top=False)
    shot(page, viewer, mode, "desktop")

    page.evaluate(FIRST_MOBILE_LAYOUT, 390)
    page.set_viewport_size({"width": 390, "height": 950})
    first = until(page, "() => window.firstDockLayout")
    opening = first["stack"]
    assert opening["playerHeight"] > layout["playerHeight"], "the mobile player did not wrap more"
    if not opening["exportBottom"] <= opening["playerTop"]:
        problems.append(f"Mobile first layout: export overlaps player: {opening}")
    if (
        not opening["fit"]
        or not opening["playerTop"] < opening["playerBottom"] <= opening["navTop"]
    ):
        problems.append(f"Mobile first layout: dock does not fit: {opening}")
    footer = first["footer"]
    if not (footer["focus"] and footer["hit"] and footer["bottom"] <= footer["coverTop"] + 1):
        problems.append(f"Mobile first layout: footer focus obscured: {footer}")
    player = first["player"]
    if not player["hit"]:
        problems.append(f"Mobile first layout: player button obscured: {player}")

    layout = page.evaluate(STACK)
    if (
        not layout["exportBottom"]
        <= layout["playerTop"]
        < layout["playerBottom"]
        <= layout["navTop"]
    ):
        problems.append(f"Mobile stack overlaps: {layout}")
    more.evaluate("node => node.scrollIntoView({block: 'end'})")
    clear(more, "#exports", problems, "Mobile footer scroll to end", top=False)
    shot(page, viewer, mode, "mobile")


def sweep(page: Page, viewer: Viewer, problems: list[str], *, keys_only: bool) -> None:
    press = activate(page, viewer, keys_only)
    mode = "keys" if keys_only else "pointer"
    page.set_viewport_size({"width": 1280, "height": 800})
    visit(page, viewer, "#/sweep?order=frequency")
    table = page.get_by_role("table", name="Signals found")
    expect(table).to_contain_text("EX Test 20")
    preceding = table.get_by_role("link", name="EX Test 10", exact=True)
    following = table.get_by_role("row").filter(has_text="EX Test 11").get_by_role("button")
    viewer.tab_to(page, following, most=250)
    scroll = '[role="region"][aria-label="Signals found"]'
    page.locator(scroll).evaluate("node => node.scrollIntoView({block: 'start'})")
    header = f"{scroll} thead"
    park(preceding, header, scroller=scroll)
    page.keyboard.press("Shift+Tab")
    clear(preceding, header, problems, "Sweep previous row")
    shot(page, viewer, mode, "sweep")

    history = page.get_by_role("button", name="History of EX pager at 150.000 MHz")
    press(history)
    dialog = page.get_by_role("dialog", name="Signal history")
    visits = dialog.get_by_role("region", name="Visits when heard")
    links = visits.get_by_role("link", name="Recording 1", exact=True)
    links.nth(1).wait_for()
    viewer.tab_to(page, links.nth(1))
    link = links.first
    header = "dialog.sweep-box .dlg-h"
    # Move past the initial dialog inset so its header is already stuck when park() measures it.
    dialog.evaluate("node => { node.scrollTop = 24; }")
    park(link, header, scroller="dialog.sweep-box")
    page.keyboard.press("Shift+Tab")
    clear(link, header, problems, "Sweep history dialog")
    shot(page, viewer, mode, "sweep-dialog")


def exercise(page: Page, viewer: Viewer, *, keys_only: bool) -> None:
    recording = Recording(
        "clearview", "EX-Receiver-1", datetime(2025, 10, 26, 3, 15, tzinfo=UTC), 150_000_000
    )
    recording.add("calls", "nfm", 10, 8, seconds=8, status="audio", file="ex-clearview.mp3")
    load(viewer, recording)
    call = keys(viewer)["ex-clearview.mp3"]
    prepare(viewer)
    fill_sweep(viewer.pg)
    viewer.pg.execute(
        """INSERT INTO viewer_derived.sweep_signal
        (sweep, position, key, scan, additional, hz, width_hz, type, confidence, levels, hidden)
        SELECT %s, n + 4, gen_random_uuid(), 'main', false, 150100000 + n * 1000,
            12000, 'EX Test ' || n, 'measured', '{"EX-A":10}', false
        FROM generate_series(1, 24) n""",
        (SNAPSHOT,),
    )
    viewer.pg.execute(
        "INSERT INTO viewer_derived.sweep_source VALUES (%s, 1, 'done', false, 2400000)",
        (SNAPSHOT,),
    )
    viewer.pg.execute(
        """INSERT INTO viewer_derived.sweep_hearing
        (sweep, signal, visit, at, radio, stage, seconds, hz, level_db, duty, recording)
        SELECT %s, %s, n, '2025-01-01T11:00Z', 'EX-A', 'long', 60, 150000000, 12, 0.25, 1
        FROM generate_series(3, 20) n""",
        (SNAPSHOT, PAGER),
    )
    problems: list[str] = []
    search(page, viewer, call, problems, "keys" if keys_only else "pointer")
    docks(page, viewer, call, problems, keys_only=keys_only)
    sweep(page, viewer, problems, keys_only=keys_only)
    assert not problems, "Focus clearance:\n" + "\n".join(problems)


def check(page: Page, viewer: Viewer) -> None:
    exercise(page, viewer, keys_only=False)


def keyboard(page: Page, viewer: Viewer) -> None:
    exercise(page, viewer, keys_only=True)
