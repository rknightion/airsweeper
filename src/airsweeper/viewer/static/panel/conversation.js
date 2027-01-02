// The conversation of a call: every call of it in time order, and the button that plays it.
//
// To play is one event on the document, "viewer:play", with detail {calls: [{key, rec, t, seconds,
// who}], start}: the calls to play in order, and the index of the first one. A player that takes it
// calls preventDefault(), as core/player.js does. If that did not load, the plain player of the browser
// plays them here.
import { get, send } from "../core/api.js";
import { confirm } from "../core/dialog.js";
import { h, styles } from "../core/dom.js";
import { apply, askName, publicItem } from "../core/editing.js";
import { redraw } from "../core/focus.js";
import { count, mhz, seconds } from "../core/format.js";
import { icon } from "../core/icons.js";
import { badge, button, check, partyChip, protectionBadge } from "../core/parts.js";
import { heard, seekTurn, timed } from "../core/player.js";
import { question } from "../core/results.js";
import { address, openItem } from "../core/router.js";
import { keep, settings } from "../core/settings.js";
import { channelWho, possible, registerLookup } from "../core/suggestions.js";
import { date, dateOf, full, time } from "../core/time.js";
import { editTranscript } from "./edits.js";
import { compare } from "./shared/readings.js";
import { lines, path } from "./shared/item.js";
import { QUALITY_NOTE, segmentConfidence, segmentPill, transcriptPill } from "./shared/transcript-quality.js";
import { changeVoice, voiceSettings } from "./shared/voices.js";

const AUDIO = {
  __proto__: null, // the state comes from the server
  encrypted: ["lock", "Encrypted, details only"],
  left_out: ["gap", "Sound of this type is not kept"],
  not_stored: ["gap", "No sound was stored"],
};
const SAID = {
  __proto__: null,
  waiting: ["clock", "Transcript is waiting"],
  too_short: ["warn", "too short to trust"],
  failed: ["warn", "Transcript failed"],
  no_speech: ["call", "No speech was heard"],
  not_possible: ["gap", "No transcript is possible"],
  none: ["q", "No transcript"],
};
const REASONS = {
  __proto__: null,
  "call identifier": "The network gave these calls one number, so they are one conversation.",
  group: "They are calls to one talkgroup with short pauses between them.",
  private: "They are calls between the same two radios with short pauses between them.",
  "channel and tone": "They have the same frequency and squelch tone, with short pauses between them.",
  "channel and access": "They have the same frequency, slot and code, with short pauses between them.",
  channel: "They have the same frequency, with short pauses between them. Nothing else links them.",
};

const same = (a, b) => a?.key === b?.key && a?.rec === b?.rec;
const itemOf = (call) => ({ key: call.key, rec: call.recording });
const called = (who) => (who?.name ? `${who.name} (${who.value})` : who?.value);
const has = (value) => value !== null && value !== undefined;
const isGroup = (who) => Boolean(who && String(who.scheme || "").endsWith("-group"));
const identity = (call) => `${call.key} ${call.recording}`;

function confidenceBadge(reading, prefix = "") {
  const pill = transcriptPill(reading, prefix);
  if (!pill) return null;
  return h("span", { class: "badge confidence-pill", title: pill.detail, "data-tip": pill.detail,
    "aria-label": pill.detail }, pill.label);
}

function segmentBadge(part, id) {
  const pill = segmentPill(part);
  if (!pill) return null;
  return h("small", { class: "badge confidence-pill segment-pill", id, title: pill.detail,
    "data-tip": pill.detail, "aria-label": pill.detail }, pill.label);
}

function jumpTo(name) {
  const target = document.getElementById(`panel-${name}`);
  if (!target) return;
  if (target.tagName === "DETAILS") target.open = true;
  target.scrollIntoView({ block: "start" });
  const heading = target.querySelector("h3, summary, h2");
  if (heading) {
    heading.setAttribute("tabindex", "-1");
    heading.focus({ preventScroll: true });
  }
}

let wanted; // the call whose conversation shall play as soon as it is here
const KEEP = 20;
const kept = new Map(); // what the reader opened of a conversation, by call and search, for coming back
let shown; // {item, play} of the conversation in the panel

/** The button of a result: open the call and play its whole conversation from the start. */
export const playButton = (item, title) =>
  button("Play conversation", () => {
    if (same(shown?.item, item)) return shown.play();
    wanted = item;
    return openItem(item);
  }, { cls: "small play-all", icon: "play", name: "play conversation", tip: "Play conversation", aria: `Play conversation: ${title}` });

/** The time range of the search on this screen, which may also be in what was typed. */
function search() {
  try {
    const { t, during, ...filters } = address().filters;
    return question(filters);
  } catch {
    return {}; // another screen's own filters
  }
}

const state = ([picture, text], cls = "") => h("span", { class: `badge ${cls}`.trim() }, icon(picture), text);

function memory(item, about) {
  const name = JSON.stringify([item.key, about]);
  const mine = kept.get(name) || { sides: [], why: false, copies: new Set() };
  kept.delete(name);
  kept.set(name, mine); // the newest is last
  if (kept.size > KEEP) kept.delete(kept.keys().next().value);
  return mine;
}

function join({ gap, uncertain }) {
  const pause = gap > 0 ? `${seconds(gap)} pause` : "No pause";
  return h("li", { class: uncertain ? "join guess" : "join" }, uncertain ? `${pause}. Joined by a guess` : pause);
}

function checked(endpoint, about, signal) {
  if (address().screen !== "calls") return null;
  const during = address().filters.during?.[0];
  const note = ({ t, mode, text }) => h("p", {}, h("span", { class: "quiet small" }, `${full(t)} · ${mode || "Message"} `), text);
  const body = h("div", { "aria-live": "polite" });
  const label = "Checked messages during calls";
  let loaded = false;
  async function toggle({ target }) {
    if (!target.open || loaded) return;
    loaded = true;
    body.textContent = "Loading messages…";
    try {
      const { messages, more_messages: more, message_match: match } = await get(endpoint, { ...about, messages: "1", during }, signal);
      if (signal.aborted) return;
      if (!messages) body.textContent = "Messages are unavailable for this call.";
      else if (!messages.length) body.textContent = "No checked messages to show.";
      else body.replaceChildren(...[
        more && h("p", {}, "Only the first 100 messages are shown."),
        match && h("div", {}, h("strong", {}, "Later match"), note(match)),
        ...messages.map(note),
      ].filter(Boolean));
    } catch (error) {
      loaded = false;
      if (!signal.aborted) body.textContent = error.message;
    }
  }
  return h("section", { "aria-label": label }, h("details", { open: !!during, on: { toggle } }, h("summary", {}, label), body));
}

function reasons({ grouping, total, calls }, mine) {
  if (!grouping) {
    const why = calls[0].status === "failed" ? "The decoder failed on this call, so it was not grouped." : "This call has not been grouped yet.";
    return h("p", { class: "quiet small" }, why);
  }
  const { reason, uncertain, version, limit_seconds: limit } = grouping;
  return h("details", { open: mine.why, on: { toggle: ({ target }) => (mine.why = target.open) } }, h("summary", {}, "Why these calls are together"),
    h("p", {}, total === 1 ? "No other call was close enough to join this one." : REASONS[reason] || reason),
    uncertain && total > 1 && h("p", {}, "This is a guess. A pause can also be the end of one conversation and the start of another."),
    lines([
      { label: "Grouped by", value: reason },
      { label: "Longest pause", ...(limit === null ? { hidden: "not known for this version" } : { value: limit, as: "seconds" }) },
      { label: "Rule version", value: version },
    ]));
}

export default {
  title: "Conversation",
  async render(item, ctx) {
    const { signal } = ctx;
    const forget = () => {
      if (same(wanted, item)) wanted = undefined;
    };
    if (!same(wanted, item)) wanted = undefined;
    signal.addEventListener("abort", forget); // Play can also be pressed while this loads
    styles("screens/calls.css");
    const about = { recording: item.rec, ...search() };
    // A setting can change in Calls while either of the first two replies is in flight.
    let version = 0, pages = 0, refreshing, ready = false;
    document.addEventListener("viewer:voices", () => {
      version++;
      pages++;
      if (ready) refreshing = refreshVoices(version);
    }, { signal });
    const endpoint = path(item, "conversation");
    let found, controls, reading, editable, detail;
    do {
      reading = version;
      found = reading ? await get(endpoint, about, signal) : await ctx.load(endpoint, about);
      if (signal.aborted || found.several || !found.calls.length) {
        forget();
        return null;
      }
      [controls, editable, detail] = await Promise.all([
        found.calls.some((call) => call.audio === "stored")
          ? get("/calls/voices", {}, signal).catch(() => null) : null,
        ctx.load(`/edits/items/${found.key}`, { recording: found.recording }).catch(() => null),
        ctx.load(path(item), { recording: item.rec }).catch(() => null),
      ]);
      if (signal.aborted) return null;
    } while (reading !== version);
    const selected = found.calls.find((call) => same(itemOf(call), itemOf(found)));
    if (selected?.audio === "stored") ctx.canQueue();
    const linked = address().screen === "calls" ? Number(address().filters.t?.[0]) : NaN;
    const remembered = memory(item, about);
    const correction = detail?.corrections?.find((one) => one.field === "transcript")?.corrected;
    const explanation = h("p", { class: "quiet small" }, "The words are automatic text and may contain mistakes. ", QUALITY_NOTE);
    const colours = new Map();
    if (signal.aborted) return null;
    const segments = new Map();
    let active;
    document.addEventListener("viewer:time", ({ detail }) => {
      const parts = segments.get(`${detail.key} ${detail.rec}`);
      const next = parts?.findLast(({ start, end }) => detail.seconds >= start && detail.seconds < end)?.node;
      if (active === next) return;
      active?.removeAttribute("aria-current");
      active = next;
      active?.setAttribute("aria-current", "true");
      if (active && settings.followWords) active.scrollIntoView({ block: "nearest" });
    }, { signal });
    if (selected?.copy_of) remembered.copies.add(selected.copy_of);
    const list = h("ol", { class: "talk", "aria-label": "Calls in time order" });
    const timeline = h("div", { class: "turn-timeline", role: "group", "aria-label": "Turn timeline" });
    const top = h("div");
    const bottom = h("div");
    const status = h("p", { class: "small", role: "status" });
    const player = h("audio", { controls: true, hidden: true, preload: "none", "aria-label": "Sound of this conversation" });
    const broken = new Map(); // why the sound of a call did not play, by key
    let queue = [];
    let at = -1;
    let changing = false;
    let firstOriginal, lastOriginal;

    async function boundary(work) {
      if (changing || signal.aborted) return;
      changing = true;
      status.textContent = "";
      try {
        await work();
      } catch (error) {
        if (!signal.aborted) status.textContent = error.message;
      } finally {
        changing = false;
      }
    }

    function saveBoundary(call, value, confirmed) {
      return apply({ kind: "boundary", items: [publicItem(call)], was: call.boundary ?? null, value, ...(confirmed && { confirm: true }) });
    }

    async function merge(call) {
      const last = found.calls.at(-1);
      const edge = [last.t, last.key, last.recording].join(" ");
      // Find the next call on this channel, not the next card in a possibly filtered or ranked list.
      const filter = question({ kind: "call", call_visibility: "all", type: call.type, freq: call.freq_hz, from: last.t });
      let after;
      for (let page = 0; page < 4; page++) {
        const reply = await get("/search", { ...filter, sort: "oldest", after, limit: 25 }, signal);
        const next = reply.items.find((row) => [row.t, row.key, row.recording].join(" ") > edge);
        if (next) {
          const group = await get(path(next, "conversation"), { recording: next.recording }, signal);
          if (signal.aborted) return;
          const target = group.calls?.find((row) => same(itemOf(row), itemOf(next)));
          if (!target) throw new Error("The next call changed. Reload the conversation and try again.");
          confirm({ title: "Merge with next conversation?", action: "Merge",
            text: `Join the conversation at ${full(target.t)} to this one? This joins the two conversations even across different talkgroups or a long pause.`,
            onConfirm: () => boundary(() => saveBoundary(target, publicItem(call), true)),
          });
          return;
        }
        after = reply.after;
        if (!after) throw new Error("No later call of this type was found on this channel.");
      }
      throw new Error("The next call could not be found in time. Try again.");
    }

    function boundaryControls(call) {
      const state = call.boundary && badge(call.boundary === "start" ? "Starts a conversation by hand" : "Manually joined");
      if (call.copy_of || !editable?.writable) return state;
      const split = call.boundary !== "start" && (call !== firstOriginal || found.earlier > 0);
      const join = call === lastOriginal && !found.later && call.type && call.freq_hz != null;
      return [state, (split || join) && h("div", { class: "acts" },
        split && button("Split conversation here", () => boundary(() => saveBoundary(call, "start")), { cls: "link small", name: `split ${identity(call)}` }),
        join && button("Merge with next", () => boundary(() => merge(call)), { cls: "link small" }))];
    }

    const ask = (call, side) => get(path(call, "conversation"), { ...about, recording: call.recording, side }, signal);

    /** Add the calls before or after those that are here. One at a time, or some would come twice. */
    let last = Promise.resolve();
    const more = (side) => (last = last.catch(() => {}).then(async () => {
      remembered.sides.push(side); // until the reader comes back, unless it failed
      try {
        await add(side);
      } catch (error) {
        if (!signal.aborted) remembered.sides.pop();
        throw error;
      }
    }));

    async function add(side) {
      // Re-read a page that predates a name save or policy change.
      const current = pages;
      await refreshing;
      signal.throwIfAborted();
      if (current !== pages) return add(side);
      if (!(side === "before" ? found.earlier : found.later)) return;
      const next = await ask(side === "before" ? found.calls[0] : found.calls.at(-1), side);
      if (current !== pages) return add(side);
      if (next.start !== found.start || next.total !== found.total) {
        const regrouped = await get(path(item, "conversation"), about, signal);
        if (current !== pages) return add(side);
        editors.clear();
        found = regrouped;
      } else if (side === "before") found = { ...found, earlier: next.earlier, calls: [...next.calls, ...found.calls] };
      else found = { ...found, later: next.later, calls: [...found.calls, ...next.calls] };
      draw();
    }

    async function press(side) {
      try {
        await more(side);
      } catch (error) {
        if (signal.aborted) return;
        status.textContent = error.retry === undefined ? "More calls did not load." : error.message;
      }
    }

    /** Play from this call on, or from the start. All of it is loaded first. */
    async function play(from) {
      const audition = from?.copy_of;
      try {
        while (!audition && (found.earlier || found.later)) await more(found.earlier ? "before" : "after");
      } catch (error) {
        if (signal.aborted) return;
        status.textContent = error.retry === undefined ? "The rest of the conversation did not load." : error.message;
        return;
      }
      const calls = audition ? [from] : found.calls.filter((call) => call.audio === "stored" && !call.copy_of);
      if (!calls.length) {
        status.textContent = "There is no sound to play.";
        return;
      }
      const first = from ? calls.findIndex((call) => same(itemOf(call), itemOf(from))) : 0;
      if (first < 0) {
        status.textContent = "There is no sound to play.";
        return;
      }
      const detail = { calls: calls.map((call) => ({ ...itemOf(call), t: call.t, seconds: call.seconds, who: called(call.speaker) })), start: first, prefer: !audition };
      if (!document.dispatchEvent(new CustomEvent("viewer:play", { cancelable: true, detail }))) return;
      queue = calls;
      broken.clear();
      go(first);
    }

    let preparing = false;
    async function download(copy) {
      if (preparing) return;
      preparing = true;
      status.textContent = `Preparing ${copy} audio…`;
      try {
        const query = new URLSearchParams({ recording: found.recording, copy });
        const reply = await fetch(`/api/v1${path(found, "conversation/audio")}?${query}`, { signal });
        if (!reply.ok) {
          status.textContent = (await reply.json()).error.message;
          return;
        }
        const data = await reply.blob();
        if (signal.aborted) return;
        const href = URL.createObjectURL(data);
        h("a", { href, download: `conversation-${copy}.mp3` }).click();
        setTimeout(() => URL.revokeObjectURL(href), 1000);
        status.textContent = `Download started: ${copy} audio.`;
      } catch {
        if (!signal.aborted) status.textContent = "The conversation could not be downloaded.";
      } finally {
        preparing = false;
      }
    }

    function go(index) {
      at = index;
      const call = queue[at];
      player.hidden = !call;
      status.textContent = call ? `Playing ${at + 1} of ${queue.length}` : broken.size ? "The end. Some calls could not be played." : "The end of the conversation.";
      draw();
      if (!call) return;
      player.src = `/api/v1${path(call, "audio")}?recording=${encodeURIComponent(call.recording)}`;
      player.play().catch((error) => {
        // A missing file is told by the error event, and a new source stops the play before it.
        if (error.name === "NotAllowedError") status.textContent = "Press Play in the player to start.";
      });
    }

    async function failed() {
      const call = queue[at];
      let why = "The sound did not play";
      try {
        const { original } = await get(path(call, "audio/state"), { recording: call.recording }, signal);
        why = original.message || why;
      } catch {
        // The first words are enough.
      }
      if (signal.aborted || call !== queue[at]) return;
      broken.set(call.key, why);
      go(at + 1);
    }

    /** How a copy differs: by its receiver, or by where the one receiver was tuned. */
    function other(copy) {
      const one = found.calls.find((call) => call.key === copy.copy_of);
      if (one && one.receiver === copy.receiver && copy.freq_hz !== null) return `tuned to ${mhz(copy.freq_hz)}`;
      return `heard by ${copy.receiver || "another receiver"}${copy.freq_hz === null ? "" : ` at ${mhz(copy.freq_hz)}`}`;
    }

    // One editor per profile. Loading an earlier page must not move an open draft.
    const editors = new Map();
    function voice(turn) {
      const profile = turn.profile;
      const owner = editors.get(profile);
      if (owner?.turn === turn) return owner.node;
      const range = turn.first_sample === null ? "" : ` · ${seconds(turn.first_sample / 16000)} to ${seconds(turn.stop_sample / 16000)}`;
      const even = Number(turn.label.split(" ")[1]) % 2 === 0;
      const tag = h("span", { class: `badge voice${even ? " even" : ""}` }, turn.name || turn.label, range);
      if (!profile || !controls?.writable) return tag;
      if (owner) return h("span", {}, tag, " ", button("Edit voice name", () => {
        // The editor may be in the folded copies of another reception.
        for (let parent = owner.node; parent; parent = parent.parentElement) {
          if (parent.tagName === "DETAILS") parent.open = true;
        }
        owner.input.focus();
      }, { cls: "link small" }));

      const input = h("input", { "aria-label": "Private voice name", maxlength: 80, value: turn.name || "", autocomplete: "off" });
      const save = h("button", { class: "btn small" }, "Save name");
      let latest;
      async function submit(event) {
        event.preventDefault();
        if (save.disabled) return;
        const submitted = input.value;
        const request = latest = Symbol();
        const current = () => !signal.aborted && editors.get(profile)?.node === editor && latest === request;
        save.disabled = true;
        try {
          await send("POST", "/calls/voices", { profile, name: submitted });
          if (!current()) return;
          pages++;
          const name = submitted.trim() || null;
          for (const call of found.calls) {
            for (const other of call.turns || []) if (other.profile === profile) other.name = name;
          }
          tag.textContent = (name || turn.label) + range;
          if (input.value === submitted) input.value = name || "";
          status.textContent = "Private name saved.";
          draw();
        } catch (error) {
          if (current()) status.textContent = error.message;
        } finally {
          if (current()) save.disabled = false;
        }
      }
      const forgetProfile = button("Delete this profile", async () => {
        forgetProfile.disabled = true;
        try {
          await changeVoice({ purge: "profile", profile: turn.profile });
          status.textContent = "Voice profile deleted. Recordings kept.";
        } catch (error) {
          status.textContent = error.message;
          forgetProfile.disabled = false;
        }
      }, { cls: "small danger" });
      const editor = h("details", {}, h("summary", {}, tag), h("form", { class: "voice-form", on: { submit } }, input, save, forgetProfile));
      editors.set(profile, { turn, node: editor, input });
      return editor;
    }

    function transcript(call) {
      const parts = timed(call.transcript);
      const playable = call.audio === "stored";
      if (!parts || (!playable && !parts.some(segmentConfidence))) return call.transcript.text;
      const buttons = [];
      const shown = parts.flatMap((part, i) => {
        const { start, end, text } = part;
        const label = segmentConfidence(part);
        const node = playable && button(text, () => seekTurn(call, start), { cls: "link small", tip: `Play from ${seconds(start)}` });
        if (node) buttons.push({ start, end, node });
        if (!label) return [node || text, " "];
        const id = `confidence-${call.key}-${call.recording}-${i}`;
        if (node) node.setAttribute("aria-describedby", id);
        return [h("span", {}, node || text, " ", segmentBadge(part, id)), " "];
      });
      if (playable) segments.set(identity(call), buttons);
      return shown;
    }

    function line(call) {
      const mine = call.recording === found.recording ? found.key : undefined;
      const audible = call.audio === "stored";
      const playing = heard(call);
      const now = queue[at] === call || playing.now;
      const { transcript: said } = call;
      const problem = broken.get(call.key) || playing.problem;
      const speaker = called(call.speaker);
      if (speaker && !colours.has(speaker)) colours.set(speaker, colours.size % 8 + 1);
      const score = !call.encrypted && confidenceBadge(said);
      const spoken = said.state === "too_short" ? state(SAID.too_short)
        : !call.encrypted && said.state === "done" && [
          score,
          h("span", { class: "said", "data-tip": said.model && `Automatic text by ${said.model}` }, transcript(call)),
        ];
      const alt = said.alternative;
      const text = call.copy_of ? [call.key === mine && spoken, badge(`Copy: the same call, ${other(call)}`)]
        : [spoken || !call.encrypted && state(SAID[said.state] || SAID.none),
          protectionBadge(call.protection || (call.encrypted ? "encrypted" : "clear"), {
            headerOnly: call.header_only, keySource: call.key_source,
          }),
          alt && h("span", { class: "said" }, h("small", {}, `Alternative from ${alt.agreeing} of ${alt.tunings} tunings. `), compare(said.text, alt.text)),
          AUDIO[call.audio] && state(AUDIO[call.audio]), problem && state(["warn", problem], "bad")];
      const cls = [call.key === mine && "mine", now && "now", call.copy_of && "copy"].filter(Boolean).join(" ");
      const head = h("div", { class: "turn-head" },
        button(speaker || (call.turns?.length ? "Speaker turns" : "Speaker not known"), () => openItem(itemOf(call)),
          { cls: speaker ? `link speaker voice-${colours.get(speaker)}` : "link", name: `open ${call.key}`,
            tip: `${full(call.t)}. Open this call` }),
        h("time", { class: "turn-time", datetime: call.t }, time(call.t)),
        call.seconds !== null && call.seconds !== undefined && h("span", { class: "turn-duration quiet small" }, seconds(call.seconds)),
        has(call.slot) && h("span", { class: "badge turn-access" }, `TS${call.slot}`),
        has(call.colour) && h("span", { class: "badge turn-access" }, `CC ${call.colour}`),
        has(call.ran) && h("span", { class: "badge turn-access" }, `RAN ${call.ran}`),
        has(call.nac) && h("span", { class: "badge turn-access" }, `NAC ${call.nac}`),
        call.network && h("span", { class: "badge turn-access" }, `Network ${call.network}`));
      return h("li", { class: cls || undefined, "aria-current": call.key === mine && "true", "data-call": call.key },
        audible ? button("", () => play(call), { cls: "icon", icon: "play", name: `play ${call.key}`,
          aria: call.copy_of ? `Play copy ${other(call)}` : `Play from the call at ${time(call.t)}` })
          : h("span", { class: "btn icon off", "aria-hidden": "true" }, icon(call.encrypted ? "lock" : "gap")),
        h("div", { class: "line" },
          head,
          call.key === mine && h("b", { class: "small" }, "This call"),
          call.voice_matching_off && h("small", {}, "Voice matching is off for this call."),
          (call.turns || []).map(voice), text, boundaryControls(call),
          call.key === mine && typeof correction === "string" && h("p", {}, h("b", {}, "Corrected: "), correction),
          editable?.writable && h("div", { class: "acts" },
            call.speaker?.id && button(call.speaker.name ? "Rename" : "Name", () => askName(call.speaker), { cls: "link small", tip: `${call.speaker.name ? "Rename" : "Name"} ${called(call.speaker)}` }),
            said.state === "done" && button("Edit transcript", () => editTranscript(itemOf(call), ctx), { cls: "link small" }))));
    }

    const early = (call) => Boolean(found.from) && call.t < found.from; // both are UTC in one form
    const late = (call) => Boolean(found.to) && call.t >= found.to;

    function copies(key, calls, at) {
      const toggle = ({ target }) => {
        if (target.isConnected) remembered.copies[target.open ? "add" : "delete"](key);
      };
      const label = calls.length === 1 ? "1 copy" : `${count(calls.length)} copies`;
      return h("li", { class: "copies" },
        h("details", { open: remembered.copies.has(key), on: { toggle } },
          h("summary", { "data-name": `copies ${key}` }, `${label} of the call at ${time(at)}`), h("ol", {}, calls.map(line))));
    }

    function draw() {
      // Remember focus before moving an editor from the previous row.
      redraw(renderRows);
    }

    function drawTimeline() {
      const originals = found.calls.filter((call) => !call.copy_of && Number.isFinite(Date.parse(call.t)));
      timeline.hidden = !originals.length;
      if (!originals.length) return timeline.replaceChildren();
      const starts = originals.map((call) => Date.parse(call.t));
      const ends = originals.map((call, i) => starts[i] + Math.max(0, Number(call.seconds) || 0) * 1000);
      const from = Math.min(...starts);
      const span = Math.max(1, Math.max(...ends) - from);
      const current = queue[at];
      const children = [];
      let previousEnd = null;
      for (let i = 0; i < originals.length; i++) {
        const call = originals[i];
        const start = starts[i], end = Math.max(ends[i], start + 1);
        if (previousEnd !== null && start > previousEnd) {
          const gap = (start - previousEnd) / 1000;
          children.push(h("span", { class: "timeline-gap", title: `${seconds(gap)} pause`,
            style: { left: `${((previousEnd - from) / span) * 100}%`,
              width: `${((start - previousEnd) / span) * 100}%` } }));
        }
        const speaker = called(call.speaker);
        const colour = speaker ? colours.get(speaker) || 1 : 0;
        const active = Boolean(current && same(itemOf(current), itemOf(call)));
        const audible = call.audio === "stored";
        const node = button("", () => {
          const row = list.querySelector(`[data-call="${call.key}"]`);
          row?.scrollIntoView({ block: "nearest" });
          if (audible) play(call);
        }, { cls: `timeline-seg voice-${colour}`, name: `timeline ${call.key}`, pressed: active,
          aria: `${speaker || "Call"} at ${time(call.t)}, ${seconds(call.seconds || 0)}`,
          tip: audible ? `${speaker || "Call"} at ${time(call.t)}. Play this turn`
            : `${speaker || "Call"} at ${time(call.t)}. No sound to play` });
        node.style.left = `${((start - from) / span) * 100}%`;
        node.style.width = `${Math.max(1.5, ((end - start) / span) * 100)}%`;
        node.dataset.call = call.key;
        children.push(node);
        previousEnd = end;
      }
      timeline.replaceChildren(...children);
    }

    function renderRows() {
      segments.clear();
      active = undefined;
      firstOriginal = found.calls.find((call) => !call.copy_of);
      lastOriginal = found.calls.findLast((call) => !call.copy_of);
      const rows = [];
      let before;
      // A preferred copy can come after another tuning, or on the next page.
      for (const [key, group] of Map.groupBy(found.calls, (call) => call.copy_of || call.key)) {
        const [call] = group;
        if (before && early(before) && !early(call)) rows.push(h("li", { class: "edge" }, `Your time range starts here, ${full(found.from)}`));
        if (before && !late(before) && late(call)) rows.push(h("li", { class: "edge" }, `Your time range ends here, ${full(found.to)}`));
        if (call.joined) rows.push(join(call.joined));
        if (!before || dateOf(before.t) !== dateOf(call.t)) rows.push(h("li", { class: "day" }, date(call.t)));
        const originals = group.filter((one) => !one.copy_of);
        rows.push(...originals.map(line));
        const others = group.filter((one) => one.copy_of);
        if (others.length) rows.push(copies(key, others, (originals[0] || call).t));
        before = call;
      }
      const rest = (n, side, words) => (n ? [button(`${count(n)} ${words}`, () => press(side), { cls: "link", name: side })] : []);
      top.replaceChildren(...rest(found.earlier, "before", "earlier calls"));
      bottom.replaceChildren(...rest(found.later, "after", "later calls"));
      list.replaceChildren(...rows);
      drawTimeline();
      explanation.hidden = !found.calls.some((call) => !call.encrypted && call.transcript.state === "done");
    }

    player.addEventListener("ended", () => go(at + 1));
    player.addEventListener("error", failed);
    signal.addEventListener("abort", () => {
      player.pause(); // it would go on without a page around it
      player.removeAttribute("src");
      if (shown?.play === whole) shown = undefined;
    });
    document.addEventListener("viewer:playing", draw, { signal });
    async function refreshVoices(mine) {
      // Clear stale names immediately, even if the following read fails.
      editors.clear();
      for (const call of found.calls) delete call.turns;
      draw();
      try {
        const updated = await get(path(item, "conversation"), about, signal);
        if (signal.aborted || version !== mine || updated.several || !updated.calls.length) return;
        found = updated;
        draw();
      } catch (error) {
        if (!signal.aborted) status.textContent = error.message;
      }
    }
    ready = true;
    const whole = () => play();
    shown = { item, play: whole };
    draw();

    const [first] = found.calls;
    const facts_ = [
      `${count(found.total - found.copies)} ${found.total - found.copies === 1 ? "call" : "calls"}`,
      found.copies && `${count(found.copies)} ${found.copies === 1 ? "copy" : "copies"}`, first.title, called(first.to),
    ].filter(Boolean);
    const headerCall = selected || first;
    const channelName = found.channel_name ?? headerCall?.channel_name ?? null;
    const suggestion = found.suggestion ?? headerCall?.suggestion ?? null;
    const hz = Number(headerCall?.freq_hz);
    const type = headerCall?.type;
    const originals = found.calls.filter((call) => !call.copy_of);
    const groupCall = found.calls.find((call) => isGroup(call.to));
    const talkgroup = first.to || groupCall?.to || null;
    const talkgroupRole = isGroup(talkgroup) ? "group" : "receiver";
    const channelLabel = channelName || (Number.isInteger(hz) && hz > 0 ? mhz(hz) : null);
    const mode = [...new Set(found.calls.map((call) => call.title || call.type).filter(Boolean))].join(" / ");
    const distinct = (name, format) =>
      [...new Set(originals.map((call) => call[name]).filter(has))].map(format).join(" / ");
    const slots = distinct("slot", (v) => `TS${v}`);
    const colourCodes = distinct("colour", (v) => `CC ${v}`);
    const rans = distinct("ran", (v) => `RAN ${v}`);
    const nacs = distinct("nac", (v) => `NAC ${v}`);
    const networks = [...new Set(originals.map((call) => call.network).filter(Boolean))]
      .map((v) => `Network ${v}`).join(" / ");
    const speakers = [...new Set(originals.map((call) => called(call.speaker)).filter(Boolean))];
    const spanSeconds = found.start && found.end && Number.isFinite(Date.parse(found.start)) && Number.isFinite(Date.parse(found.end))
      ? Math.max(0, (Date.parse(found.end) - Date.parse(found.start)) / 1000)
      : originals.reduce((n, call) => n + (Number(call.seconds) || 0), 0);
    const header = h("header", { class: "conv-header" },
      h("div", { class: "conv-heading" },
        talkgroup && partyChip(talkgroup, { role: talkgroupRole, writable: Boolean(editable?.writable),
          labelClass: isGroup(talkgroup) ? "conv-talkgroup" : "" }),
        channelLabel && h("span", { class: channelName ? "channel-name" : "freq conv-channel" }, channelLabel),
        channelName && Number.isInteger(hz) && hz > 0 && h("span", { class: "freq quiet small" }, mhz(hz)),
        suggestion && h("span", { class: "tag suggestion" }, possible(suggestion.label))),
      h("div", { class: "conv-chips" },
        mode && h("span", { class: "badge conv-mode" }, mode),
        slots && h("span", { class: "badge" }, slots),
        colourCodes && h("span", { class: "badge" }, colourCodes),
        rans && h("span", { class: "badge" }, rans),
        nacs && h("span", { class: "badge" }, nacs),
        networks && h("span", { class: "badge" }, networks),
        spanSeconds > 0 && h("span", { class: "badge conv-duration" }, `Duration ${seconds(spanSeconds)}`)),
      speakers.length > 0 && h("div", { class: "conv-speakers", role: "list", "aria-label": "Speakers" },
        speakers.map((name) => h("span", { class: "tag speaker-chip", role: "listitem" }, name))),
      h("nav", { class: "conv-jumps", "aria-label": "Conversation sections" },
        [["Summary", "summary"], ["Edits", "edits"], ["Identities", "identities"]].map(([label, key]) =>
          button(label, () => jumpTo(key), { cls: "link small", name: `jump to ${key}` }))));
    const targets = [];
    if (type && Number.isInteger(hz) && hz > 0 && hz <= 6e9) targets.push({ who: channelWho(type, hz, channelName), label: "channel" });
    if (first.to && String(first.to.scheme || "").endsWith("-group")) targets.push({ who: first.to, label: "talkgroup" });
    const topActions = [
      found.calls.some((call) => call.audio === "stored") && button(found.total - found.copies === 1 ? "Play call" : "Play conversation", whole, { cls: "main small", icon: "play", name: "play all" }),
      targets.length > 0 && button("Register lookup", () => registerLookup({ hz, type, targets, signal }), { cls: "small", name: "register lookup" }),
    ].filter(Boolean);
    for (const side of remembered.sides.splice(0)) press(side); // as it was before the reader left
    if (same(wanted, item)) whole();
    forget();
    return h("div", { class: "conversation" },
      header,
      h("p", { class: "quiet small" }, facts_.join(", ")),
      h("p", { class: "quiet small" }, `Began ${full(found.start ?? first.t)}`),
      topActions.length > 0 && h("div", { class: "acts" }, ...topActions),
      found.grouping && !found.calls.some((call) => call.encrypted || (!call.copy_of && call.audio !== "stored")) &&
        h("div", { class: "acts", role: "group", "aria-label": "Download conversation as MP3" },
          button("Download original", () => download("original"), { cls: "small", icon: "down" }),
          button("Download cleaned", () => download("cleaned"), { cls: "small", icon: "down" })),
      selected?.audio === "stored" && Number.isFinite(linked) && linked >= 0 &&
        button(`Play from ${seconds(linked)}`, () => seekTurn(selected, linked), { cls: "small" }),
      player, status,
      found.calls.some((call) => timed(call.transcript)) && check("Follow spoken words", { checked: settings.followWords,
        on: { change: ({ target }) => keep({ followWords: target.checked }) } }),
      explanation, timeline, top, list, bottom, checked(endpoint, about, signal), selected?.audio === "stored" && controls?.writable && voiceSettings(signal, selected, controls), reasons(found, remembered));
  },
};
