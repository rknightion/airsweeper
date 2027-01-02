"""Four cross-screen journeys on one private search copy and an invented radio service."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import cast
from urllib.parse import parse_qs, urlsplit

import psycopg
from playwright.sync_api import Locator, Page, expect

from tests.viewer.data import Recording
from tests.viewer.test_edits import World
from tests.viewer.test_signal import CENTRE, RATE, Bench, Cut, digest, message
from tools.viewer import check_calls, check_edits, check_live, check_measure
from tools.viewer.check_player import until
from tools.viewer.check_search import of, prepare, rows, settled, shown, stored, visit
from tools.viewer.run import Viewer

EDITS = True
GROUP = "EX-TG-Garden"
NAME = "Garden team"
Press = Callable[[Locator], None]


def evening(day: int, calls: int) -> Recording:
    made = Recording(
        f"garden-{day}", "EX-A", datetime(2026, 6, day, 17, tzinfo=UTC), CENTRE, minutes=120
    )
    for i in range(calls + 1):
        # Same channel and hour, but one other group must not acquire the tag or count.
        made.add(
            "calls",
            "dmr",
            3600 + i * 60,
            source="EX-401",
            talkgroup=GROUP if i < calls else "EX-TG-Other",
            group=True,
            seconds=4,
            status="ok",
        )
    return made


@contextmanager
def viewer_settings(folder: Path, pg: psycopg.Connection) -> Iterator[str]:
    with TemporaryDirectory(dir=folder) as scratch:
        root = Path(scratch)
        settings = SimpleNamespace(read_dsn=pg.info.dsn, edit_dsn=pg.info.dsn)
        world = cast(World, SimpleNamespace(pg=pg, folder=root, settings=settings))
        bench = Bench(world, root / "sets")
        # At 24 kHz the workbench needs at least 512 stored samples per transform.
        bench.load(message(20, name="Alternating levels", seconds=0.04), alone=True)
        bench.write(
            [Cut(20, 0.04, rate=24000, wave=check_measure._keyed)],
            info={"recording_uid": digest("recording 1")},
        )
        fixture = Viewer("", "light", pg)
        check_calls.load(fixture, evening(5, 3), evening(6, 2))
        prepare(fixture)
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(bench.read).result(90)
        # This journey exercises the default WAV player. The Live check covers local streams.
        live = check_live.legacy_settings(folder, pg)
        with check_live.service():
            yield live + f"[viewer.roots.clips]\nprefix='/invented/sets'\nfolder='{bench.root}'\n"


def params(page: Page) -> dict[str, list[str]]:
    return parse_qs(urlsplit(page.url).fragment.partition("?")[2])


def measure(page: Page, viewer: Viewer, press: Press) -> None:
    rec = Bench.recording().hex
    [key] = stored(viewer, "r.uid=%s", rec)
    visit(page, viewer, f"#/messages?recording={rec}")
    row = (
        page.get_by_role("table", name="Messages", exact=True)
        .get_by_role("row")
        .filter(has_text="Alternating levels")
    )
    press(row.get_by_role("button"))
    press(row.get_by_role("link", name="View signal"))
    expect(page.get_by_role("heading", name="Signal workbench")).to_be_visible()
    assert params(page) == {"key": [key], "recording": [rec]}
    press(page.get_by_role("button", name="Open raw clip"))
    with page.expect_response(lambda r: "/measure?" in r.url) as response:
        press(page.get_by_role("link", name="Measure this range"))
    trace = response.value.json()["trace"]
    assert params(page)["key"] == [key] and params(page)["recording"] == [rec]
    assert (trace["first"], trace["samples"]) == (20 * RATE, RATE // 25)
    high = [f is not None and f > CENTRE for f in trace["frequency_hz"]]
    symbols = 1 + sum(a != b for a, b in pairwise(high))
    assert symbols == 48
    estimate = page.get_by_label("Rate estimate")
    expect(estimate).to_have_text("")
    press(page.get_by_label("Symbols", exact=True))
    page.keyboard.type(str(symbols))
    expect(estimate).to_contain_text("1200 symbols/s")
    press(page.get_by_role("button", name="Save bookmark"))
    permanent = page.get_by_role("link", name="Permanent link")
    expect(permanent).to_be_visible()
    address = permanent.evaluate("link => link.href")
    # A recipient has neither the sender's session history nor their local storage.
    browser = page.context.browser
    assert browser
    recipient = browser.new_context(color_scheme=viewer.theme)
    try:
        other = recipient.new_page()
        other.goto(address)
        expect(other.get_by_label("Rate estimate")).to_contain_text("1200 symbols/s")
        expect(other.get_by_label("Symbols", exact=True)).to_have_value("48")
        link = other.get_by_role("region", name="Signal A").get_by_role(
            "link", name="Workbench", exact=True
        )
        href = link.get_attribute("href")
        assert href
        workbench = parse_qs(urlsplit(href).fragment.partition("?")[2])
        assert workbench["key"] == [key] and workbench["recording"] == [rec]
    finally:
        recipient.close()
    page.reload()
    expect(estimate).to_contain_text("1200 symbols/s")
    expect(page.get_by_label("Symbols", exact=True)).to_have_value("48")


def name_and_tag(page: Page, viewer: Viewer, press: Press) -> None:
    visit(page, viewer, f"#/search?id=dmr-group::{GROUP}")
    settled(page)
    press(rows(page).first)
    panel = page.get_by_role("complementary", name="Details")
    press(panel.get_by_role("button", name=f"Name {GROUP} on DMR talkgroup"))
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("textbox", name="Name")).to_be_focused()
    page.keyboard.type(NAME)
    press(dialog.get_by_role("button", name="Save", exact=True))
    press(panel.get_by_role("link", name=f"{NAME} ({GROUP}) on DMR talkgroup", exact=True))
    expect(page.get_by_role("heading", name=GROUP, exact=True)).to_be_visible()
    settled(page)
    press(page.get_by_role("button", name="Tag 5 items"))
    expect(dialog.get_by_role("textbox", name="Tag")).to_be_focused()
    page.keyboard.type(check_edits.TAG)
    press(dialog.get_by_role("button", name="Add tag"))
    expect(page.locator("#toast")).to_contain_text("5 of 5 changed")
    page.reload()
    settled(page)
    expect(page.get_by_text(NAME, exact=True).first).to_be_visible()
    expected = set(
        viewer.pg.execute(
            f"""SELECT e.event_key,r.uid FROM event e JOIN recording r ON r.id=e.recording_id
        WHERE {of(GROUP, "dmr-group")}""".encode()
        ).fetchall()
    )
    assert len(expected) == 5 and check_edits.tags_now(viewer) == expected
    assert set(shown(page)) == {key for key, _ in expected}


def compare(page: Page, viewer: Viewer, press: Press) -> None:
    visit(page, viewer, f"#/analysis?id=dmr-group::{GROUP}")
    for name in ("First evening", "Second evening", "Compare"):
        press(page.get_by_role("button", name=name, exact=True))
    expect(page).to_have_url(re.compile("independent="))
    for i, n in enumerate((3, 2)):
        bar = (
            page.locator(".period")
            .nth(i)
            .get_by_role("table", name="Hour")
            .get_by_role("link", name="19:00 BST")
        )
        expect(bar).to_have_text(str(n))
        press(bar)
        settled(page)
        assert urlsplit(page.url).fragment.startswith("/search?")
        expected = stored(
            viewer,
            f"{of(GROUP, 'dmr-group')} AND e.t>=%s AND e.t<%s",
            datetime(2026, 6, 5 + i, 18, tzinfo=UTC),
            datetime(2026, 6, 5 + i, 19, tzinfo=UTC),
        )
        assert len(expected) == n and shown(page) == expected
        page.go_back()
        expect(bar).to_have_text(str(n))


def listen(page: Page, viewer: Viewer, press: Press) -> None:
    visit(page, viewer, "#/live")
    frequency = page.get_by_label("Frequency (MHz)")
    expect(frequency).to_be_enabled()
    viewer.tab_to(page, frequency)
    page.keyboard.type("100.125")
    press(page.get_by_role("button", name="Tune", exact=True))
    expect(page.locator("#view canvas")).to_be_visible()
    press(page.get_by_role("button", name="Listen", exact=True))
    expect(page.get_by_text("Hearing A", exact=True)).to_be_visible()
    until(page, "document.querySelector('#view audio').currentTime > 0.1")
    press(page.get_by_role("button", name="Record A"))
    strip = page.get_by_role("region", name="Live recordings")
    expect(strip).to_contain_text("100.125 MHz NFM")
    peer = check_live._peer
    [record] = peer.recordings
    assert (record["radio"], record["hz"], record["seconds"]) == ("A", 100125000, 60)
    press(page.get_by_role("button", name=re.compile("^B .*planned")))
    expect(page.get_by_role("button", name="Record B")).to_be_disabled()
    expect(page.get_by_text("Hearing A", exact=True)).to_be_visible()
    press(strip.get_by_role("button", name="Stop A"))
    expect(strip).to_contain_text("partial")
    assert peer.stops == [f"/v1/recordings/{check_live.PASS}/stop"]
    press(strip.get_by_role("link", name="Processing"))
    expect(page.get_by_text("Part 1: queued")).to_be_visible()
    # Stand in for the harvest after the stop, not for the viewer's saved-items API.
    saved = Recording(
        check_live.PASS, record["radio"], datetime.fromisoformat(record["began"]), record["hz"]
    )
    saved.heard("example", 1, decoded={"text": "Example after tuning"})
    check_calls.load(viewer, saved)
    rec = saved.source["uid"][:32]
    viewer.pg.execute(
        "UPDATE recording SET setup=%s WHERE uid=%s",
        (json.dumps({"capture": {"pass_name": check_live.PASS}}), rec),
    )
    peer.stage = "done"
    press(page.get_by_role("link", name="See items from recording 1"))
    settled(page)
    assert params(page)["recording"] == [rec]
    [key] = stored(viewer, "r.uid=%s", rec)
    assert shown(page) == [key]
    expect(rows(page)).to_contain_text("Example after tuning")


def journeys(page: Page, viewer: Viewer, keys: bool) -> None:
    press = check_edits.activate(page, viewer, keys, most=400)
    for journey in (measure, name_and_tag, compare, listen):
        journey(page, viewer, press)
        if folder := os.getenv("RELEASE_SHOTS"):
            path = "keys" if keys else "pointer"
            page.screenshot(
                path=Path(folder) / f"{journey.__name__}-{viewer.theme}-{path}.png", full_page=True
            )


def check(page: Page, viewer: Viewer) -> None:
    journeys(page, viewer, False)


def keyboard(page: Page, viewer: Viewer) -> None:
    journeys(page, viewer, True)
