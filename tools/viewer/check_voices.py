"""Name and forget invented private profiles in a conversation, without any speech."""

from playwright.sync_api import expect

from tests.viewer.data import calls, voices
from tools.viewer.check_calls import keys, line, load
from tools.viewer.check_player import until
from tools.viewer.check_search import prepare, visit

EDITS = True


def _open(page, viewer):
    load(viewer, *calls.recordings())
    key = keys(viewer)["ex-night-early.mp3"]
    voices.prepare(viewer.pg)
    voices.seed(viewer.pg, key)
    prepare(viewer)
    page.clock.set_fixed_time(calls.DAY)
    visit(page, viewer, f"#/calls?item={key}")
    target = line(page, key)
    until(page, "document.querySelectorAll('.talk .voice').length === 2")
    expect(target).to_contain_text("speaker 2")
    return target


def _hold_reply(page, part):
    # Capture the actual server response before changing the draft or policy.
    page.evaluate(
        """part => {
          delete window.release;
          const real = window.fetch;
          window.fetch = async (url, options) => {
            // The list request to /calls/conversations can be cancelled when the panel opens.
            const endpoint = new URL(url, location.href);
            const matches = part.startsWith("/") ? endpoint.pathname.endsWith(part) : endpoint.search.includes(part);
            if (!matches) return real(url, options);
            window.fetch = real;
            const reply = await real(url, options);
            const body = await reply.json();
            await new Promise(done => { window.release = done; });
            return Response.json(body, {status: reply.status});
          };
        }""",
        part,
    )


def check(page, viewer):
    target = _open(page, viewer)
    target.locator("summary").click()
    draft = target.get_by_label("Private voice name")
    draft.fill("Example violet")
    # Moving playback to the next call asks the conversation to redraw.
    page.evaluate("document.dispatchEvent(new CustomEvent('viewer:playing'))")
    expect(draft).to_be_visible()
    expect(draft).to_be_focused()
    expect(draft).to_have_value("Example violet")
    _hold_reply(page, "/calls/voices")
    target.get_by_role("button", name="Save name").click()
    until(page, "typeof window.release === 'function'")
    draft.fill("Example green")
    page.evaluate("release()")
    expect(target.locator("summary")).to_contain_text("Example violet")
    expect(draft).to_be_visible()
    expect(draft).to_have_value("Example green")
    page.reload()
    expect(target.locator("summary")).to_contain_text("Example violet")

    # Delay the detail panel after it has read the call but before it displays names.
    url = page.url
    visit(page, viewer, "#/calls")
    expect(page.get_by_text("Private voice profiles", exact=True)).to_be_visible()
    _hold_reply(page, "/conversation")
    page.goto(url)
    until(page, "typeof window.release === 'function'")
    page.get_by_text("Private voice profiles", exact=True).click()
    page.get_by_role("button", name="Compare voices: on").click()
    expect(page.get_by_role("button", name="Compare voices: off")).to_be_visible()
    page.evaluate("release()")
    expect(target).to_be_visible()
    expect(target, "Old names appeared after disabling comparison").not_to_contain_text(
        "Example violet"
    )
    expect(target.locator(".voice")).to_have_count(0)
    page.get_by_role("button", name="Compare voices: off").click()
    expect(target.locator("summary")).to_contain_text("Example violet")
    page.get_by_text("Voice settings for this call", exact=True).click()
    page.get_by_role("button", name="451.100 MHz: on").click()
    expect(target.locator(".voice")).to_have_count(0)
    page.get_by_role("button", name="451.100 MHz: off").click()
    expect(target.locator("summary")).to_contain_text("Example violet")
    mode = page.get_by_role("button", name="nfm: on")
    mode.click()
    expect(target.locator(".voice")).to_have_count(0)
    page.get_by_role("button", name="nfm: off").click()
    expect(target.locator("summary")).to_contain_text("Example violet")
    target.locator("summary").click()
    target.get_by_role("button", name="Delete this profile").click()
    expect(target.locator("summary")).to_have_count(0)
    expect(target.locator(".voice")).to_have_count(2)
    expect(target).to_contain_text("Voice matching is off for this call.")
    page.reload()
    expect(target).to_contain_text("Voice matching is off for this call.")
    expect(target).not_to_contain_text("Example violet")
    page.get_by_text("Voice settings for this call", exact=True).click()
    assert viewer.pg.execute("SELECT count(*) FROM radio.voice_profile").fetchone() == (0,)

    page.get_by_role("button", name="Delete profiles on this channel").scroll_into_view_if_needed()

    # Both pages refer to the same profile. The earlier page has already read
    # the old name when the operator saves a new one on the visible page.
    load(viewer, calls.long())
    files = keys(viewer)
    first, current = files["ex-long-0.mp3"], files["ex-long-225.mp3"]
    voices.seed(viewer.pg, current)
    viewer.pg.execute(
        """INSERT INTO radio.voice_turn(
        event_id,ordinal,conversation,model,label,first_sample,stop_sample,profile)
        SELECT e.id,1,m.conversation,'fixture','speaker 1',0,48000,p.id
        FROM radio.event e JOIN radio.conversation_members m ON m.call=e.id
        CROSS JOIN radio.voice_profile p WHERE e.event_key=%s""",
        (first,),
    )
    visit(page, viewer, f"#/calls?item={current}")
    here = line(page, current)
    expect(here.locator("summary")).to_be_visible()
    _hold_reply(page, "side=before")
    page.get_by_role("button", name="earlier calls").click()
    until(page, "typeof window.release === 'function'")
    here.locator("summary").click()
    here.get_by_label("Private voice name").fill("Example blue")
    here.get_by_role("button", name="Save name").click()
    expect(here.locator("summary")).to_contain_text("Example blue")
    page.evaluate("release()")
    earlier = line(page, first)
    expect(earlier.locator(".voice").first, "An older page lost the saved name").to_contain_text(
        "Example blue"
    )
    expect(page.get_by_label("Private voice name"), "One editor per profile").to_have_count(1)
    earlier.get_by_role("button", name="Edit voice name").click()
    expect(here.get_by_label("Private voice name")).to_be_focused()

    # Save on one visit and hold its reply after the write. Reopen the panel,
    # save again, then deliver the older reply last.
    _hold_reply(page, "/calls/voices")
    here.get_by_label("Private voice name").fill("Example red")
    save = here.get_by_role("button", name="Save name")
    save.click()
    until(page, "typeof window.release === 'function'")
    expect(save).to_be_disabled()
    page.evaluate("location.hash = '#/calls'")
    expect(here).to_have_count(0)
    page.evaluate("key => location.hash = '#/calls?item=' + key", current)
    # The first call may be present on reopening because the extra page is remembered.
    expect(here.locator(".voice").first).to_contain_text("Example red")
    page.locator(".talk summary:has(.voice)").first.click()
    editor = page.get_by_label("Private voice name")
    editor.fill("Example green")
    page.get_by_role("button", name="Save name").click()
    expect(here.locator(".voice").first).to_contain_text("Example green")
    page.evaluate("release()")
    until(page, "async () => { await new Promise(requestAnimationFrame); return true; }")
    expect(here.locator(".voice").first).to_contain_text("Example green")
    page.reload()
    expect(here.locator(".voice").first).to_contain_text("Example green")


def keyboard(page, viewer):
    target = _open(page, viewer)
    viewer.tab_to(page, target.locator("summary"), most=400)
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    page.keyboard.type("Example amber")
    page.keyboard.press("Enter")
    expect(target.locator("summary")).to_contain_text("Example amber")
    viewer.tab_to(page, page.get_by_text("Private voice profiles", exact=True), most=240)
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Compare voices: off")).to_be_visible()
    expect(target.locator(".voice")).to_have_count(0)
    page.keyboard.press("Enter")
    expect(target.locator("summary")).to_contain_text("Example amber")

    load(viewer, calls.long())
    files = keys(viewer)
    first = files["ex-long-0.mp3"]
    voices.seed(viewer.pg, first)
    visit(page, viewer, f"#/calls?item={files['ex-long-225.mp3']}")
    earlier = page.get_by_role("button", name="earlier calls")
    expect(earlier).to_be_visible()
    _hold_reply(page, "side=before")
    viewer.tab_to(page, earlier, most=1500)
    page.keyboard.press("Enter")
    until(page, "typeof window.release === 'function'")
    # Jump back to the filters instead of tabbing past every call's editing controls.
    page.keyboard.press("/")
    expect(page.get_by_role("combobox", name="Search the calls")).to_be_focused()
    viewer.tab_to(page, page.get_by_text("Private voice profiles", exact=True), most=1500)
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    with page.expect_response(lambda r: "/conversation?" in r.url and "side=" not in r.url):
        page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Compare voices: off")).to_be_visible()
    page.evaluate("release()")
    expect(line(page, first)).to_be_attached()
    expect(line(page, first).locator(".voice")).to_have_count(0)
