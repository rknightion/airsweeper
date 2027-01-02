"""Play a conversation, see and change the queue, and go on after a move, a reload and other sound."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import Locator, Page, expect

from airsweeper import listen_enhance
from tests.viewer.data import calls
from tools.viewer.check_calls import keys, line, load
from tools.viewer.check_search import prepare, settled, visit
from tools.viewer.check_search import rows as results
from tools.viewer.run import Viewer

SOUND = True
COPIES = True
LAMPS = ("zero", "one", "two", "three")
AUDIO = "document.querySelector('#player audio')"
MODULE = "(await import(new URL('/core/player.js', location.origin).href))"


def tone(path: Path, seconds: float, *silent: tuple[float, float], pitch: int = 440) -> None:
    """A made tone with silence in these places."""
    quiet = "+".join(f"between(t,{a},{b})" for a, b in silent) or "0"
    wave = f"aevalsrc='if({quiet},0,0.4*sin(2*PI*{pitch}*t))':d={seconds}:s=8000"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", wave, path],
        check=True, timeout=60,
    )  # fmt: skip


def begin(page: Page, viewer: Viewer) -> dict[str, str]:
    """Four calls with sound in one conversation, two analogue ones in another, and one encrypted."""
    load(viewer, *calls.recordings(calls.lamp(45, "zero", source="EX-303")))
    key = {Path(name).stem.removeprefix("ex-lamp-"): one for name, one in keys(viewer).items()}
    calls.transcripts(viewer.pg, {f"ex-lamp-{name}.mp3": one for name, one in key.items()})
    parts = [
        {"start": 0, "end": 1.5, "text": "bring the lantern", "confidence": None},
        {"start": 2, "end": 4, "text": "to EX-Mill", "confidence": None},
    ]
    viewer.pg.execute(
        "UPDATE transcript SET segments=%s WHERE event_key=%s", (json.dumps(parts), key["three"])
    )
    prepare(viewer)
    assert viewer.audio and viewer.copies
    for folder in (viewer.audio, viewer.copies):
        for old in folder.iterdir():
            old.unlink()
    for number, name in enumerate((*LAMPS, "copy")):
        tone(viewer.audio / f"ex-lamp-{name}.mp3", 1, pitch=300 + 60 * number)
    tone(viewer.audio / "ex-night-late.mp3", 8, (1, 7))
    tone(viewer.audio / "ex-night-early.mp3", 30)
    page.clock.set_fixed_time(calls.DAY)
    show(page, viewer, key["three"])
    return key


def show(page: Page, viewer: Viewer, one: str) -> None:
    visit(page, viewer, f"#/calls?item={one}")
    settled(page)
    expect(line(page, one)).to_have_attribute("aria-current", "true")


def player(page: Page) -> Locator:
    return page.get_by_role("region", name="Player")


def says(page: Page, words: str | re.Pattern[str], timeout: float = 15_000) -> None:
    expect(player(page).get_by_role("status")).to_have_text(words, timeout=timeout)


def press(page: Page, name: str) -> None:
    player(page).get_by_role("button", name=name, exact=True).click()


def queue(page: Page) -> Locator:
    return page.get_by_role("list", name="Calls in the queue").get_by_role("listitem")


def open_queue(page: Page) -> None:
    player(page).get_by_role("button", name="Queue: ").click()
    expect(queue(page).first).to_be_visible()


def shut(page: Page) -> None:
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)


def names(page: Page) -> list[str]:
    return [text.split(",")[0] for text in queue(page).locator("b").all_inner_texts()]


def times(page: Page) -> list[str]:
    return [text.split(", ")[1] for text in queue(page).locator("b").all_inner_texts()]


def place(page: Page) -> float:
    return page.evaluate(f"{AUDIO}.currentTime")


def paused(page: Page) -> bool:
    return page.evaluate(f"{AUDIO}.paused")


def until(page: Page, what: str, timeout: float = 10, arg: object = None) -> Any:
    """Playwright's own wait_for_function needs eval, which the content policy of the page refuses."""
    end = time.monotonic() + timeout
    while not (found := page.evaluate(what, arg)):
        assert time.monotonic() < end, f"this did not come true: {what}"
        page.wait_for_timeout(50)
    return found


def reaches(page: Page, seconds: float, timeout: float = 10) -> None:
    until(page, f"{AUDIO}.currentTime >= {seconds}", timeout)


def watch(page: Page) -> None:
    """Note each sound that starts: which call, and how fast."""
    page.evaluate(
        f"""() => {{ window.starts = []; const audio = {AUDIO};
        audio.addEventListener('playing', () => window.starts.push(
            [audio.dataset.source.split('/items/')[1].split('/')[0], audio.playbackRate,
             audio.dataset.source.includes('copy=cleaned')])) }}"""
    )


def starts(page: Page) -> list[str]:
    return list(dict.fromkeys(key for key, _, _ in page.evaluate("window.starts")))


def play(page: Page, *wanted: str, start: int = 0) -> None:
    """The same event as the conversation sends, for calls that are in no conversation together."""
    page.evaluate(
        """([calls, start]) => document.dispatchEvent(new CustomEvent('viewer:play', { cancelable: true, detail: {
            calls: calls.map(([key, rec]) => ({ key, rec, t: '2025-07-10T17:00:00Z', seconds: 1, who: 'EX-1' })), start } }))""",
        [[one.split() for one in wanted], start],
    )


def where(viewer: Viewer, one: str) -> str:
    [(uid,)] = viewer.pg.execute(
        "SELECT r.uid FROM event e JOIN recording r ON r.id=e.recording_id WHERE event_key=%s",
        (one,),
    ).fetchall()
    return f"{one} {uid.hex}"


def check(page: Page, viewer: Viewer) -> None:
    key = begin(page, viewer)
    timeline_without_sound(page, viewer, key)
    whole_conversation(page, key)
    the_queue(page, viewer, key)
    twice(page, key)
    another_tuning(page, viewer)
    end_and_seek(page, viewer, key)
    screens_and_reload(page, viewer, key)
    long_call(page, viewer, key)
    silence(page, viewer, key)
    controls(page, viewer, key)
    cleaned(page, viewer, key)
    other_sound(page, viewer, key)
    words(page, viewer, key)
    never_encrypted(page, viewer, key)
    a_file_that_went(page, viewer, key)
    storage_that_is_away(page, viewer, key)
    gone_and_moved(page, viewer, key)


def timeline_without_sound(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """A turn without stored sound only jumps to its row; it never replaces the queue."""
    early = where(viewer, key["ex-night-early"])
    play(page, early)
    reaches(page, 0.2)
    press(page, "Pause")
    says(page, "Paused 1 of 1")
    segments = page.locator("#panel .turn-timeline .timeline-seg")
    expect(segments).to_have_count(5)
    missing = page.locator(f"#panel .turn-timeline .timeline-seg[data-call='{key['audio']}']")
    expect(missing).to_have_count(1)
    page.evaluate("""() => {
        window.played = [];
        document.addEventListener('viewer:play', event => { window.played.push(event.detail); }, { capture: true });
    }""")
    missing.click()
    page.wait_for_timeout(100)
    expect(line(page, key["audio"])).to_be_in_viewport()
    assert page.evaluate("window.played.length") == 0
    says(page, "Paused 1 of 1")
    assert key["ex-night-early"] in page.evaluate(f"{AUDIO}.dataset.source")
    assert paused(page)
    playable = page.locator(f"#panel .turn-timeline .timeline-seg[data-call='{key['one']}']")
    expect(playable).to_have_count(1)
    playable.click()
    until(page, f"{AUDIO}.dataset.source?.includes('{key['one']}')")
    assert not paused(page)
    played = page.evaluate("window.played")
    assert len(played) == 1
    assert played[0]["start"] == 1
    assert [one["key"] for one in played[0]["calls"]] == [
        key[name] for name in ("zero", "one", "two", "three")
    ]
    press(page, "Clear the queue and close the player")
    expect(player(page)).to_be_hidden()
    show(page, viewer, key["three"])


def whole_conversation(page: Page, key: dict[str, str]) -> None:
    """Four calls in time order at the chosen speed, and then it stops."""
    watch(page)
    expect(player(page)).to_be_hidden()
    page.get_by_role("button", name="Play conversation", exact=True).click()
    player(page).get_by_role("combobox", name="Speed").select_option("1.5")
    expect(line(page, key["one"])).to_have_class("now", timeout=10_000)
    says(page, "The end of the queue.")
    assert starts(page) == [key[name] for name in LAMPS]
    assert {rate for one, rate, _ in page.evaluate("window.starts") if one != key["zero"]} == {1.5}
    page.wait_for_timeout(1200)
    assert paused(page) and starts(page) == [key[name] for name in LAMPS]
    expect(page.locator(".conversation audio")).to_be_hidden()
    press(page, "Play from the start")
    says(page, "Playing 2 of 4")
    press(page, "Pause")
    says(page, "Paused 2 of 4")
    assert page.evaluate(f"{AUDIO}.playbackRate") == 1.5
    player(page).get_by_role("combobox", name="Speed").select_option("1")


def the_queue(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """Who, when, from where, and what is wrong. Every row can be moved, removed and played."""
    turn = line(page, key["one"])
    for _ in range(2):  # opening the same call again must work too
        page.locator("#panel").evaluate("el => el.scrollTop = el.scrollHeight")
        player(page).locator(".player-title").click()
        expect(turn.get_by_role("button", name="EX-301")).to_be_focused()
        above_player(page, turn)
    expect(line(page, key["copy"])).to_be_hidden()
    page.locator(".talk summary").click()
    line(page, key["copy"]).get_by_role("button", name="EX-302").click()
    page.locator("#panel").get_by_role("button", name="Add to queue").click()
    says(page, "Paused 2 of 5")
    assert viewer.audio
    (viewer.audio / "ex-lamp-three.mp3").rename(viewer.audio / "kept")
    open_queue(page)
    rows = queue(page)
    expect(rows).to_have_count(5)
    assert times(page) == ["17:59:45", "17:59:50", "17:59:55", "18:00:01", "17:59:55"]
    assert names(page) == ["EX-303", "EX-301", "EX-302", "EX-301", "EX-302"]
    expect(rows.nth(1)).to_have_attribute("aria-current", "true")
    expect(rows.nth(0)).to_contain_text("heard by EX-Receiver-1, 451.000 MHz")
    expect(rows.nth(4)).to_contain_text("heard by EX-Receiver-2")
    expect(rows.nth(4)).to_contain_text("Copy of a call that another receiver heard too")
    expect(rows.nth(3)).to_contain_text("No sound: ")
    expect(rows.locator(".bad")).to_have_count(1)
    expect(rows.get_by_text("Copy of a call")).to_have_count(1)
    (viewer.audio / "kept").rename(viewer.audio / "ex-lamp-three.mp3")

    rows.nth(4).get_by_role("button", name="Move up").click()
    assert times(page) == ["17:59:45", "17:59:50", "17:59:55", "17:59:55", "18:00:01"]
    rows.nth(0).get_by_role("button", name="Move down").click()
    assert times(page)[:2] == ["17:59:50", "17:59:45"]
    expect(rows.nth(0)).to_have_attribute("aria-current", "true")
    rows.nth(4).get_by_role("button", name="Play next").click()
    assert times(page) == ["17:59:50", "18:00:01", "17:59:45", "17:59:55", "17:59:55"]
    rows.nth(3).get_by_role("button", name="Remove").click()
    expect(rows).to_have_count(4)
    rows.nth(3).get_by_role("button", name="Play now").click()
    expect(rows.nth(3)).to_have_attribute("aria-current", "true")
    rows.nth(0).get_by_role("button", name="Play again").click()
    expect(rows.nth(0)).to_have_attribute("aria-current", "true")
    # What plays goes too, and the next one takes its place.
    rows.nth(0).get_by_role("button", name="Remove").click()
    expect(rows.nth(0)).to_have_attribute("aria-current", "true")
    assert times(page)[0] == "18:00:01"
    shut(page)
    says(page, "The end of the queue.")


def twice(page: Page, key: dict[str, str]) -> None:
    """A call that is in the queue already is not added without a question."""
    page.get_by_role("button", name="Play conversation", exact=True).click()
    says(page, "The end of the queue.")
    line(page, key["one"]).get_by_role("button", name="EX-301").click()
    expect(line(page, key["one"])).to_have_attribute("aria-current", "true")
    add = page.locator("#panel").get_by_role("button", name="Add to queue")
    ask = page.get_by_role("dialog", name="Already in the queue")
    for answer, order in (
        ("Leave it as it is", ["17:59:45", "17:59:50", "17:59:55", "18:00:01"]),
        ("Move to the end", ["17:59:45", "17:59:55", "18:00:01", "17:59:50"]),
        ("Add again", ["17:59:45", "17:59:55", "18:00:01", "17:59:50", "17:59:50"]),
    ):
        add.click()
        expect(ask).to_contain_text("EX-301, 17:59:50 is in the queue already.")
        ask.get_by_role("button", name=answer).click()
        expect(ask).to_have_count(0)
        open_queue(page)
        assert times(page) == order, answer
        shut(page)
    open_queue(page)
    expect(queue(page).get_by_text("In the queue more than once")).to_have_count(2)
    shut(page)
    # Several at once, of which some are new.
    press(page, "Clear the queue and close the player")
    expect(player(page)).to_be_hidden()
    add.click()
    says(page, "Paused 1 of 1")
    page.evaluate(f"location.hash = '#/calls?tab=calls&freq={calls.CHANNEL}'")
    expect(page.locator(".active")).to_contain_text("451.000 MHz")
    settled(page)
    for name in ("zero", "one", "two", "copy", "three", "audio"):
        page.locator(f"#view [data-key='{key[name]}']").get_by_role("checkbox").check()
    actions = page.get_by_role("group", name="Do something with the items")
    # One selected call has no stored sound. Only the queue narrows its scope.
    expect(actions.get_by_role("button", name="Export 6 selected")).to_be_visible()
    queue_all = actions.get_by_role("button", name="Queue 5 calls", exact=True)
    queue_all.click()
    expect(ask).to_contain_text("1 of these 5 calls is in the queue already.")
    ask.get_by_role("button", name="Add only the others").click()
    cleared = page.get_by_role("group", name="Queue change", exact=True)
    expect(cleared.get_by_text("The queue was cleared.", exact=True)).to_be_visible()
    expect(cleared.get_by_role("button", name="Undo", exact=True)).to_be_enabled()
    added = "Added 4 calls to the queue."
    announcement = page.get_by_role("status").filter(has_text=added)
    expect(announcement).to_have_text(added)
    notice = page.get_by_role("group", name="Notice", exact=True)
    expect(notice).to_have_text(added)
    expect(notice).to_be_visible()
    open_queue(page)
    assert times(page) == ["17:59:50", "17:59:45", "17:59:55", "17:59:55", "18:00:01"]
    shut(page)
    queue_all.click()
    ask.get_by_role("button", name="Move to the end").click()
    open_queue(page)
    assert times(page) == ["17:59:45", "17:59:50", "17:59:55", "17:59:55", "18:00:01"]
    expect(queue(page).nth(1)).to_have_attribute("aria-current", "true")
    shut(page)


def another_tuning(page: Page, viewer: Viewer) -> None:
    """A copy from another tuning need not have come from a second receiver."""
    press(page, "Clear the queue and close the player")
    load(viewer, calls.tuned())
    name = "ex-tuned-first-900.mp3"
    assert viewer.audio
    tone(viewer.audio / name, 1)
    show(page, viewer, keys(viewer)[name])
    page.locator("#panel").get_by_role("button", name="Add to queue").click()
    open_queue(page)
    expect(queue(page)).to_contain_text("451.1009 MHz")
    expect(queue(page)).to_contain_text("Copy of a call in the same recording")
    shut(page)


def end_and_seek(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """Replay starts the queue again, but a deliberate seek chooses a place in the last call."""
    late, early = (where(viewer, key[f"ex-night-{name}"]) for name in ("late", "early"))
    play(page, late, early, start=1)
    reaches(page, 0.5)
    press(page, "Pause")
    before = place(page)
    player(page).locator(".player-title").click()
    page.locator("#panel").get_by_role("button", name="Add to queue").click()
    page.get_by_role("button", name="Move to the end").click()
    # The close handler restores focus to Add to queue when it removes the hidden dialog.
    expect(page.locator("dialog")).to_have_count(0)
    says(page, "Paused 2 of 2")
    assert place(page) == before
    slider = player(page).get_by_role("slider", name="Place in the call")
    slider.press("Home")
    expect(slider).to_have_value("0")
    press(page, "Play")
    reaches(page, 0.2)
    slider.press("End")
    says(page, "The end of the queue.")
    page.reload()
    says(page, "The end of the queue.")
    assert paused(page)
    press(page, "Play from the start")
    says(page, "Playing 1 of 2")
    press(page, "Next call")
    reaches(page, 0.2)
    slider.press("End")
    says(page, "The end of the queue.")
    slider.fill("3")
    press(page, "Resume")
    says(page, "Playing 2 of 2")
    until(page, f"!{AUDIO}.paused && {AUDIO}.currentTime > 0")
    assert 3 <= place(page) < 4
    assert key["ex-night-early"] in page.evaluate(f"{AUDIO}.dataset.source")
    assert round(page.evaluate(f"{AUDIO}.duration")) == 30


def screens_and_reload(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """The sound goes on over every screen. A reload keeps the place and starts nothing."""
    late, early = (where(viewer, key[f"ex-night-{name}"]) for name in ("late", "early"))
    show(page, viewer, key["three"])
    play(page, late, early, start=1)
    reaches(page, 1)
    watch(page)
    before = place(page)
    for name in ("Home", "Search", "Recordings", "Calls"):
        page.get_by_role("navigation", name="Main").get_by_role("link", name=name).click()
        expect(page.get_by_role("heading", name=name, level=1)).to_be_visible()
        assert not paused(page)
    open_queue(page)
    page.go_back()
    expect(page.get_by_role("dialog")).to_have_count(
        0
    )  # it goes with the page that it was opened on
    reaches(page, before + 1)
    assert starts(page) == []  # nothing started again
    open_queue(page)
    expect(queue(page)).to_have_count(2)
    shut(page)
    then = place(page)
    page.reload()
    says(page, re.compile(r"Stopped when the page was loaded again\. Resume at 0:\d\d\."))
    page.wait_for_timeout(500)
    assert paused(page) and page.evaluate(f"!{AUDIO}.src")
    expect(player(page)).to_contain_text("Queue: 2 of 2")
    press(page, "Resume")
    says(page, "Playing 2 of 2")
    until(page, f"{AUDIO}.currentTime > 0")
    assert then - 0.5 <= place(page) <= then + 3
    press(page, "Pause")
    # What was damaged in the browser's storage is no reason to fail.
    page.evaluate("sessionStorage.setItem('airsweeper-viewer-queue', '[null]')")
    page.reload()
    expect(page.locator("#view h1")).to_be_visible()
    expect(player(page)).to_be_hidden()


def long_call(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """A large sound still uses the media element's range requests, not a full download."""
    assert viewer.audio
    path = viewer.audio / "ex-night-early.mp3"
    original = path.read_bytes()
    try:
        path.write_bytes(original * ((10 << 20) // len(original) + 1))
        with page.expect_request(lambda req: "/audio?" in req.url) as request:
            play(page, where(viewer, key["ex-night-early"]))
        reaches(page, 0.2)
        assert request.value.headers.get("range", "").startswith("bytes=")
        press(page, "Clear the queue and close the player")
    finally:
        path.write_bytes(original)


def silence(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """Six silent seconds of eight are left out when that is chosen."""
    late = where(viewer, key["ex-night-late"])
    show(page, viewer, key["three"])
    requests: list[str] = []
    page.on("request", lambda one: requests.append(one.url) if "/audio?" in one.url else None)
    page.evaluate("""() => {
        window.released = [];
        window.violations = [];
        document.addEventListener("securitypolicyviolation", e => violations.push(e.violatedDirective));
        const release = URL.revokeObjectURL;
        URL.revokeObjectURL = url => { released.push(url); release.call(URL, url); };
    }""")
    play(page, late)
    reaches(page, 2.5)
    first = page.evaluate(f"{AUDIO}.src")
    assert first.startswith("blob:")
    until(
        page,
        """() => {
          const c = document.querySelector('#player canvas');
          if (!c || !c.width || !c.height) return false;
          const alpha = x => c.getContext('2d').getImageData(x * c.width, c.height / 4, 1, 1).data[3];
          return alpha(.5) > 0 && alpha(.05) > alpha(.5);
        }""",
    )
    began, at = time.monotonic(), place(page)
    page.wait_for_timeout(1000)
    assert place(page) - at < time.monotonic() - began + 0.4, "it skipped without being asked"
    press(page, "Skip silence")
    reaches(page, 6.5, timeout=2)
    says(page, "The end of the queue.")
    assert len(requests) == 1
    assert f"/api/v1/items/{key['ex-night-late']}/audio?" in requests[0]
    assert first in page.evaluate("released"), "the last call must release its audio at the end"
    began = time.monotonic()
    press(page, "Play from the start")
    says(page, "The end of the queue.")
    assert 1.5 < time.monotonic() - began < 5
    press(page, "Skip silence")
    play(page, where(viewer, key["ex-night-early"]))
    reaches(page, 0.2)
    second = page.evaluate(f"{AUDIO}.src")
    assert second.startswith("blob:") and second != first
    play(page, late)
    reaches(page, 0.2)
    third = page.evaluate(f"{AUDIO}.src")
    assert third.startswith("blob:") and third != second
    assert second in page.evaluate("released"), "changing call must release the old audio"
    press(page, "Clear the queue and close the player")
    expect(player(page)).to_be_hidden()
    assert third in page.evaluate("released"), "closing the player must release its audio"
    assert page.evaluate("violations") == []


def controls(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """Replay the previous call, then keep the listening choices over a reload."""
    play(page, where(viewer, key["ex-night-early"]))
    reaches(page, 0.3)
    assert (
        page.evaluate("navigator.mediaSession.metadata.title")
        == player(page).locator(".player-title").inner_text()
    )
    player(page).get_by_role("slider", name="Place in the call").fill("5")
    press(page, "Audio controls")
    dialog = page.get_by_role("dialog")
    href = dialog.get_by_role("link", name="Link at").get_attribute("href")
    assert href and "&t=5." in href
    with page.expect_download() as downloaded:
        dialog.get_by_role("link", name="Download MP3").click()
    assert viewer.audio
    assert (
        downloaded.value.path().read_bytes() == (viewer.audio / "ex-night-early.mp3").read_bytes()
    )
    dialog.get_by_role("button", name="Loop this call").click()
    if folder := os.getenv("PLAYER_SHOTS"):
        page.screenshot(path=Path(folder) / f"audio-{viewer.theme}.png")
    shut(page)
    watch(page)
    player(page).get_by_role("slider", name="Place in the call").press("End")
    until(page, f"window.starts.length > 0 && {AUDIO}.currentTime < 2")
    assert starts(page) == [key["ex-night-early"]]
    press(page, "Replay Last")
    dialog.get_by_role("button").filter(has_text=re.compile(r"\d:\d\d:")).nth(1).click()
    reaches(page, 0.3)
    assert round(page.evaluate(f"{AUDIO}.duration")) == 8
    press(page, "Audio controls")
    for option in dialog.get_by_role("checkbox").all():
        option.check()
    volume = dialog.get_by_role("slider", name="Volume")
    volume.fill("42")
    page.reload()
    press(page, "Audio controls")
    expect(volume).to_have_value("42")
    for name in ("Mute", "High-pass", "Low-pass", "Automatic gain"):
        option = dialog.get_by_role("checkbox", name=name)
        expect(option).to_be_checked()
        option.uncheck()
    volume.fill("100")
    shut(page)
    visit(page, viewer, href)
    settled(page)
    page.locator("#panel").get_by_role("button", name=re.compile(r"^Play from 5")).click()
    until(page, f"{AUDIO}.readyState >= 2 && !{AUDIO}.paused")
    assert 5 <= place(page) < 7


def cleaned(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """The cleaned sound takes over at the same place. Where there is none, the page says why."""
    show(page, viewer, key["three"])
    sound = player(page).get_by_role("group", name="Sound")
    late, early = (where(viewer, key[f"ex-night-{name}"]) for name in ("late", "early"))
    play(page, where(viewer, key["one"]))
    choice = sound.get_by_role("button", name="Cleaned")
    expect(choice).to_have_attribute("aria-disabled", "true")
    expect(player(page)).to_contain_text(
        "Cleaned sound is not available. Only analogue calls have a cleaned copy."
    )
    assert viewer.audio and viewer.copies
    digest = hashlib.sha256((viewer.audio / "ex-night-early.mp3").read_bytes()).hexdigest()
    made = listen_enhance._copy_path(Path(listen_enhance.SHA256, digest), viewer.copies)
    tone(made, 29, pitch=700)
    made.chmod(0o600)
    play(page, early, late)
    expect(choice).to_have_attribute("aria-disabled", "false")
    reaches(page, 1)
    watch(page)
    before = place(page)
    choice.click()
    expect(choice).to_have_attribute("aria-pressed", "true")
    until(page, "window.starts.some(([, , cleaned]) => cleaned)")
    assert before <= place(page) < before + 3
    assert round(page.evaluate(f"{AUDIO}.duration")) == 29
    # There is no model here, so the copy of the next call cannot be made.
    viewer.expected.add(f"500 for /api/v1/items/{key['ex-night-late']}/audio/cleaned")
    press(page, "Next call")
    says(page, "This is the original. The cleaned copy could not be made.")
    reaches(page, 0.5)
    assert page.evaluate("window.starts.at(-1)[2]") is False
    sound.get_by_role("button", name="Original").click()
    expect(sound.get_by_role("button", name="Original")).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("JSON.parse(localStorage.getItem('airsweeper-viewer')).cleaned") is False


def other_sound(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """One source at a time. The live radio itself is told nothing."""
    show(page, viewer, key["three"])
    asked: list[str] = []
    page.on("request", lambda one: asked.append(f"{one.method} {one.url}"))
    early = where(viewer, key["ex-night-early"])
    play(page, early)
    reaches(page, 1)
    asked.clear()
    page.evaluate(
        """([key, rec]) => { const live = document.createElement('audio'); live.id = 'live'; live.loop = true;
        live.src = `/api/v1/items/${key}/audio?recording=${rec}`; document.querySelector('#view').append(live); return live.play(); }""",
        where(viewer, key["one"]).split(),
    )
    says(page, "Paused, because other sound is playing.")
    assert paused(page)
    at = place(page)
    page.wait_for_timeout(500)
    assert place(page) == at
    page.evaluate("document.querySelector('#live').pause()")
    toast = page.locator("#toast")
    expect(toast).to_contain_text("The other sound has stopped.")
    assert paused(page)
    toast.get_by_role("button", name="Resume").click()
    says(page, "Playing 1 of 1")
    reaches(page, at + 0.3)
    assert place(page) < at + 3
    # The other way round: saved sound that starts stops the live sound, and nothing is offered.
    page.evaluate("document.querySelector('#live').play()")
    says(page, "Paused, because other sound is playing.")
    press(page, "Resume")
    until(page, "document.querySelector('#live').paused")
    says(page, "Playing 1 of 1")
    # Live sound that ends with its screen counts as stopped.
    page.evaluate("document.querySelector('#live').play()")
    says(page, "Paused, because other sound is playing.")
    page.evaluate("document.querySelector('#live').remove()")
    says(page, re.compile("^The other sound has stopped. Resume at"))
    assert not [one for one in asked if "/live" in one or not one.startswith("GET ")]


def words(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """The part that is heard now is marked, but only when the times are known."""
    assert viewer.audio
    tone(viewer.audio / "ex-lamp-three.mp3", 6)
    said = player(page).get_by_role("group", name="Words of this call")
    three = where(viewer, key["three"])
    show(page, viewer, key["three"])
    play(page, three)
    expect(said).to_have_text("bring the lantern to EX-Mill")
    marked = said.locator("[aria-current]")
    expect(marked).to_have_text("bring the lantern")
    until(page, f"{AUDIO}.currentTime > 1.6 && {AUDIO}.currentTime < 2")
    expect(marked).to_have_count(0, timeout=300)
    expect(marked).to_have_text("to EX-Mill")
    expect(line(page, key["three"])).to_have_class("mine now")
    until(
        page,
        """() => {
          const c = document.querySelector('#player canvas');
          if (!c || !c.width || !c.height) return false;
          const ctx = c.getContext('2d');
          const alpha = x => ctx.getImageData(Math.round(x * c.width), c.height / 2, 1, 1).data[3];
          return alpha(.1) > alpha(.8) + 20;
        }""",
    )
    page.evaluate(f"{AUDIO}.pause()")
    seek = player(page).get_by_role("slider", name="Place in the call")
    seek.press("Home")
    assert place(page) == 0
    expect(marked).to_have_text("bring the lantern")
    # Clicking a timed word seeks to its start and starts playing.
    word = said.get_by_role("button", name="to EX-Mill", exact=True)
    expect(word).to_be_visible()
    word.click()
    until(page, f"{AUDIO}.currentTime >= 1.9 && !{AUDIO}.paused")
    assert 1.9 <= place(page) < 3.5
    page.evaluate(f"{AUDIO}.pause()")
    for bad in (
        [],
        [{"start": 2, "end": 1, "text": "x"}],
        [{"start": None, "end": 1, "text": "x"}],
    ):
        viewer.pg.execute(
            "UPDATE transcript SET segments=%s WHERE event_key=%s", (json.dumps(bad), key["three"])
        )
        show(page, viewer, key["three"])
        play(page, three)
        expect(said).to_have_text(calls.WORDS)
        reaches(page, 0.8)
        expect(marked).to_have_count(0)


def never_encrypted(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """Whoever asks for it, an encrypted call is skipped and its sound is not even asked for."""
    show(page, viewer, key["three"])
    asked: list[str] = []
    page.on("request", lambda one: asked.append(one.url) if "/audio?" in one.url else None)
    secret = key["encrypted-skip"]
    play(page, where(viewer, secret), where(viewer, key["zero"]))
    expect(page.locator("#toast")).to_contain_text("It is encrypted, so only its details are kept.")
    says(page, "The end of the queue. 1 call could not be played.")
    assert asked and not [url for url in asked if secret in url]
    show(page, viewer, secret)
    expect(page.locator("#panel").get_by_role("button", name="Add to queue")).to_have_count(0)
    # A direct request to the player is still refused.
    page.evaluate(f"async key => {MODULE}.add([{{key}}])", secret)
    expect(page.locator("#toast")).to_have_text(
        "Nothing was added. One was left out. It is encrypted, so only its details are kept."
    )
    assert not [url for url in asked if secret in url]
    # The same when that is known only now, after the page has read and played it.
    show(page, viewer, key["three"])
    play(page, where(viewer, key["one"]))
    reaches(page, 0.1)
    viewer.pg.execute("UPDATE event SET encrypted=true WHERE event_key=%s", (key["one"],))
    says(page, "The end of the queue.")
    asked.clear()
    press(page, "Play from the start")
    says(page, "The end of the queue. 1 call could not be played.")
    assert not asked
    assert not page.evaluate(f"{AUDIO}.getAttribute('src')")
    viewer.pg.execute("UPDATE event SET encrypted=false WHERE event_key=%s", (key["one"],))
    # And when it was only paused, so that its sound is still in the page.
    for by in ("the button", "a key of the keyboard for sound"):
        play(page, where(viewer, key["one"]))
        reaches(page, 0.1)
        press(page, "Pause")
        at = place(page)
        viewer.pg.execute("UPDATE event SET encrypted=true WHERE event_key=%s", (key["one"],))
        if by == "the button":
            press(page, "Resume")
        else:
            page.evaluate(f"{AUDIO}.play().catch(() => {{}})")
        says(page, "The end of the queue. 1 call could not be played.")
        assert not page.evaluate(f"{AUDIO}.hasAttribute('src')"), by
        assert at < 1, by
        viewer.pg.execute("UPDATE event SET encrypted=false WHERE event_key=%s", (key["one"],))


def a_file_that_went(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    show(page, viewer, key["three"])
    watch(page)
    assert viewer.audio
    (viewer.audio / "ex-lamp-one.mp3").unlink()
    viewer.expected.add(f"404 for /api/v1/items/{key['one']}/audio")
    page.get_by_role("button", name="Play conversation", exact=True).click()
    expect(page.locator("#toast")).to_contain_text("Skipped: EX-301, 17:59:50. ")
    says(page, "The end of the queue. 1 call could not be played.")
    assert starts(page) == [key[name] for name in ("zero", "two", "three")]
    expect(line(page, key["one"]).locator(".badge.bad")).to_be_visible()
    open_queue(page)
    expect(queue(page).nth(1)).to_contain_text("No sound: ")
    shut(page)


def storage_that_is_away(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """Then nothing is missing, so nothing is skipped. It goes on when the storage is back."""
    show(page, viewer, key["three"])
    assert viewer.audio
    away = viewer.audio.with_name("away")
    viewer.audio.rename(away)
    viewer.audio.mkdir()
    viewer.expected.add(f"503 for /api/v1/items/{key['two']}/audio")
    play(page, where(viewer, key["two"]), where(viewer, key["zero"]))
    says(page, re.compile("The storage folder is not there or is empty"))
    expect(player(page)).to_contain_text("Queue: 1 of 2")
    viewer.audio.rmdir()
    away.rename(viewer.audio)
    press(page, "Play")
    says(page, "Playing 2 of 2")
    says(page, "The end of the queue.")


def gone_and_moved(page: Page, viewer: Viewer, key: dict[str, str]) -> None:
    """A better decoder can give a call a new key while it is in the queue, or leave it out."""
    show(page, viewer, key["three"])
    two, zero = where(viewer, key["two"]), where(viewer, key["zero"])
    play(page, two, zero)
    says(page, "The end of the queue.")
    recording, new = two.split()[1], hashlib.sha256(b"moved").hexdigest()
    pg = viewer.pg
    pg.execute(
        "UPDATE event SET event_key_bytes=decode(%s,'hex'),uid=left(%s,32)::uuid WHERE event_key=%s", (new, new, key["two"])
    )  # fmt: skip
    pg.execute(
        """WITH i AS (INSERT INTO viewer.item(key,recording,kind,freq_hz,t,alone,event)
            SELECT event_key,%s,'call',freq_hz,t,true,id FROM radio.event WHERE event_key=%s RETURNING id),
        s AS (INSERT INTO viewer.change_set(source,edit) VALUES('worker','{}') RETURNING seq)
        INSERT INTO viewer.change(change_set,kind,subject,source,item,before,result)
        SELECT s.seq,'link','','worker',i.id,%s,'done' FROM i,s""",
        (recording, new, json.dumps({"key": key["two"], "recording": recording})),
    )
    pg.execute("DELETE FROM event WHERE event_key=%s", (key["zero"],))
    viewer.expected.add(f"404 for /api/v1/items/{key['zero']}/conversation")
    watch(page)
    press(page, "Play from the start")
    expect(page.locator("#toast")).to_contain_text("This item is not in the search copy any more.")
    says(page, "The end of the queue. 1 call could not be played.")
    assert starts(page) == [new]


def above_player(page: Page, target: Locator) -> None:
    box, bar = target.bounding_box(), player(page).bounding_box()
    assert box and bar and box["y"] >= 0 and box["y"] + box["height"] <= bar["y"]


def keyboard(page: Page, viewer: Viewer) -> None:
    key = begin(page, viewer)
    assert viewer.audio
    for name in LAMPS:
        shutil.copy(viewer.audio / "ex-night-early.mp3", viewer.audio / f"ex-lamp-{name}.mp3")
    bar = player(page)
    tab_to = lambda target: viewer.tab_to(
        page, target, most=450
    )  # past every row and inline name control
    tab_to(page.get_by_role("button", name="Play conversation", exact=True))
    page.keyboard.press("Enter")
    reaches(page, 0.5)
    tab_to(bar.get_by_role("slider", name="Place in the call"))
    page.keyboard.press("End")
    says(page, "Playing 2 of 4")
    tab_to(bar.get_by_role("button", name="Pause"))
    page.keyboard.press("Space")
    says(page, "Paused 2 of 4")
    tab_to(bar.get_by_role("slider", name="Place in the call"))
    page.keyboard.press("Home")
    for arrow, seconds in (("Right", 5), ("Left", 0), ("Left", 0), ("Up", 5), ("Down", 0)):
        page.keyboard.press("Arrow" + arrow)
        assert place(page) == seconds, f"Arrow{arrow} moved to {place(page)} instead of {seconds}"
        assert paused(page)
    tab_to(bar.get_by_role("button", name="Queue: "))
    page.keyboard.press("Enter")
    rows = queue(page)
    expect(rows).to_have_count(4)

    def act(row: int, name: str) -> None:
        tab_to(rows.nth(row).get_by_role("button", name=name))
        page.keyboard.press("Enter")

    act(3, "Move up")
    assert times(page) == ["17:59:45", "17:59:50", "18:00:01", "17:59:55"]
    expect(rows.nth(2).get_by_role("button", name="Move up")).to_be_focused()
    act(0, "Move down")
    assert times(page) == ["17:59:50", "17:59:45", "18:00:01", "17:59:55"]
    act(3, "Play next")
    assert times(page) == ["17:59:50", "17:59:55", "17:59:45", "18:00:01"]
    act(2, "Remove")
    assert times(page) == ["17:59:50", "17:59:55", "18:00:01"]
    expect(rows.nth(2).get_by_role("button", name="Remove")).to_be_focused()
    act(2, "Play now")
    expect(rows.nth(2)).to_have_attribute("aria-current", "true")
    act(0, "Play again")
    expect(rows.nth(0)).to_have_attribute("aria-current", "true")
    page.keyboard.press("Escape")
    expect(bar.get_by_role("button", name="Queue: ")).to_be_focused()
    says(page, "Playing 1 of 3")

    tab_to(page.locator("#panel").get_by_role("button", name="Add to queue"))
    page.keyboard.press("Enter")
    ask = page.get_by_role("dialog", name="Already in the queue")
    expect(ask.get_by_role("button", name="Leave it as it is")).to_be_focused()
    tab_to(ask.get_by_role("button", name="Add again"))
    page.keyboard.press("Enter")
    expect(bar).to_contain_text("Queue: 1 of 4")
    # Space works away from the buttons too, on another screen, and after a reload.
    page.keyboard.press("g")
    page.keyboard.press("h")
    expect(page.get_by_role("heading", name="Home", level=1)).to_be_focused()
    page.keyboard.press("Space")
    says(page, "Paused 1 of 4")
    page.reload()
    says(page, re.compile("^Stopped when the page was loaded again"))
    tab_to(bar.get_by_role("button", name="Resume"))
    page.keyboard.press("Enter")
    says(page, "Playing 1 of 4")
    assert not paused(page) and key
    play(page, where(viewer, key["three"]))
    reaches(page, 0.2)
    visit(page, viewer, "#/calls")
    settled(page)
    expect(bar.get_by_role("group", name="Words of this call")).to_be_visible()
    for index in range(15):
        page.keyboard.press("j")
        target = results(page).nth(index)
        expect(target).to_be_focused()
        above_player(page, target)
    for kind in ("signal", "message"):
        visit(page, viewer, f"#/search?kind={kind}")
        expect(results(page).first).to_be_visible()
        page.keyboard.press("j")
        page.keyboard.press("Enter")
        panel = page.locator("#panel")
        expect(panel.get_by_text("See the signal", exact=True)).to_be_visible()
        expect(panel.get_by_role("button", name="Add to queue")).to_have_count(0)
