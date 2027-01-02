// The one player of the viewer, in the bar at the bottom, with its queue. It stays while screens change.
//
// To play: the event "viewer:play" on the document, with detail {calls: [{key, rec, t, seconds, who}],
// start}. To add calls: add([{key, rec}]). "viewer:playing" says that heard(call) may have changed.
//
// Other sound, such as live radio, needs no event: it must be an audio element in the page. When one
// starts, this player pauses, and when it stops, this player offers to go on. When this player starts,
// it pauses that element. It never asks the server for anything about a radio or a recording.
//
// open() is the one way to a call, and load() the one place that gives the sound its address. open()
// asks the server about the call first, and the server decides again whether the call may be heard.
import { encode, link } from "./address.js";
import { get, send } from "./api.js";
import { collectionLink, nameField, saveBook } from "./collections.js";
import { edit, inform } from "./dialog.js";
import { editEvents } from "./editing.js";
import { $, $$, h, styles } from "./dom.js";
import { redraw } from "./focus.js";
import { count, mhz, seconds } from "./format.js";
import { icon } from "./icons.js";
import { protocolName } from "./names.js";
import { openCall } from "./panel.js";
import { badge, button, field } from "./parts.js";
import { mixer } from "./player-mixer.js";
import { allowed, hasPlayed, markPlayed, scanner } from "./player-scan.js";
import { measure, waveform } from "./player-wave.js";
import { keep, settings } from "./settings.js";
import { go } from "./router.js";
import { command } from "./shortcuts.js";
import { date, time } from "./time.js";
import { toast } from "./toast.js";

export { timed };

const LIST = "airsweeper-viewer-queue"; // both are for this tab only, so two tabs do not mix
const PLACE = "airsweeper-viewer-place";
const SPEEDS = [0.75, 1, 1.25, 1.5, 2, 3];
const LOOK_AHEAD = 20; // files to look for when the queue is opened. Each one is read by the server
const BIG = 8 << 20; // bytes of a file that is searched for silence
const RATE = 8000; // samples a second for that
const recent = []; // last five distinct calls heard in this tab; never save audio
const NO_SOUND = {
  __proto__: null, // the state comes from the server
  encrypted: "It is encrypted, so only its details are kept.",
  left_out: "Sound of this type is not kept.",
  not_stored: "No sound was stored for it.",
};

let queue = []; // {id, key, rec, info, problem}. info is what the server said about the call
let looping;
let more; // Play all's next page, never written to storage
let current; // the entry that plays, or would play
let wanted = false; // it shall be heard now, also while it still loads
let ended = false;
let loaded = false; // the audio element has the current entry, and not only its place
let place = 0; // where to start it when it is not loaded
let copy = "original"; // what is loaded
let states; // whether the original and the cleaned copy of the current call can be played
let gaps = []; // its silent parts, as [start, end]
let mix;
let paint;
let source;
let message = "";
let run = new AbortController(); // everything that is going on for the current call
let other; // an audio element of another part of the page that can be heard
let interrupted = false; // it stopped this player
let told = "";
let number = 0;
let audio;
let bar;
let list; // the open queue
let queueTools;
let sortOrder = 1;

const nameOf = ({ key, rec, recording = rec }) => `${key} ${recording}`;
const itemOf = ({ key, rec, info }) => ({ key: info?.key ?? key, rec: info?.recording ?? rec });
const entry = ({ key, rec = "" }, info) => ({ id: `queue-${++number}`, key, rec, info, problem: "" });
const at = () => queue.indexOf(current);
const now = () => (loaded ? audio.currentTime : place);
const plural = (n) => `${count(n)} ${n === 1 ? "call" : "calls"}`;
const path = (one, end) => `/items/${encodeURIComponent(itemOf(one).key)}/${end}`;

function clock(s) {
  const whole = Math.floor(s || 0);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

const partyName = (who) => (!who ? "" : who.name ? `${who.name} (${who.value})` : who.value);

function title({ info }) {
  if (!info) return "Call";
  return `${partyName(info.speaker) || "Speaker not known"}, ${time(info.t)}`;
}

function callMode(info) {
  const type = info?.title || info?.type || "";
  if (!type) return "";
  return protocolName(type) || type;
}

function details({ info }) {
  if (!info) return "";
  return [
    partyName(info.to),
    Number.isFinite(info.freq_hz) ? mhz(info.freq_hz) : "",
    callMode(info),
  ].filter(Boolean).join(" · ");
}

function fullTitle(entry) {
  const base = title(entry);
  const detail = details(entry);
  return detail ? `${base} · ${detail}` : base;
}

// ---- What the server knows about a call

const known = new Map(); // by key and recording
const asking = new Map();

function copyLabel(call, originals) {
  // A key can occur in several recordings, or the original can be on another page.
  if (originals?.length !== 1) return "Copy of a call";
  const [original] = originals;
  if (original.recording === call.recording) return "Copy of a call in the same recording";
  if (original.receiver && call.receiver && original.receiver !== call.receiver) {
    return "Copy of a call that another receiver heard too";
  }
  return "Copy of a call in another recording";
}

async function ask(one) {
  let found;
  try {
    found = await get(`/items/${encodeURIComponent(one.key)}/conversation`, { recording: one.rec });
  } catch (error) {
    if (error.retry !== false) throw error;
    return { missing: error.message }; // not kept, because it can come back
  }
  // One reply tells about the calls around it too, so a whole conversation needs one request.
  if (found.several) return { missing: "It is in more than one recording." };
  const originals = Map.groupBy(found.calls.filter((call) => !call.copy_of), (call) => call.key);
  for (const call of found.calls) {
    if (call.copy_of) call.copyLabel = copyLabel(call, originals.get(call.copy_of));
    known.set(nameOf(call), call);
  }
  const call = found.calls.find((each) => nameOf(each) === nameOf(found));
  if (!call) return { missing: "Only calls have sound." };
  known.set(nameOf(one), call); // it may have had another key before a better decoder moved it
  return call;
}

/** Find out about this entry. Returns why it cannot be played, or nothing. fresh: ask again. */
async function learn(one, fresh = false) {
  const name = nameOf(one);
  let call = fresh ? undefined : known.get(name);
  if (!call) {
    if (!asking.has(name)) asking.set(name, ask(one).finally(() => asking.delete(name)));
    call = await asking.get(name);
  }
  if (!call.missing) one.info = call;
  one.problem = call.missing || (call.audio === "stored" ? "" : NO_SOUND[call.audio] || "It has no sound.");
  return one.problem;
}

// ---- Playing

function stop() {
  run.abort();
  run = new AbortController();
  loaded = false;
  gaps = [];
  bar.receiver.hidden = true;
  audio.pause();
  audio.removeAttribute("src");
  audio.load(); // gives the old sound back
  delete audio.dataset.source;
  if (source) URL.revokeObjectURL(source);
  source = undefined;
  paint();
  if (navigator.mediaSession) navigator.mediaSession.metadata = null;
}

const problemWords = (error) => (error.retry === undefined ? "The sound could not be loaded." : error.message);

/** Look up the other recordings too, even when this call has not been grouped yet. */
async function receivers(one, signal) {
  let found;
  try {
    found = await get(path(one, "receptions"), { recording: itemOf(one).rec }, signal);
  } catch {
    return; // Comparison is optional. The call still has its own audio checks.
  }
  if (signal.aborted || found.transmissions !== 1 || !found.items?.length) return;
  const mine = found.items.findIndex((item) => nameOf(item) === nameOf(itemOf(one)));
  if (mine < 0) return;
  const choice = found.items.find((item) => item.preferred);
  if (one.prefer && found.decided && choice && choice !== found.items[mine]) return choice;
  const select = bar.receiver;
  select.replaceChildren(...found.items.map((item, i) => h("option", { value: i, selected: i === mine },
    `${item.receiver || `Reception ${i + 1}`} · ${mhz(item.freq_hz)}`)));
  select.onchange = () => {
    if (signal.aborted) return;
    const { key, recording } = found.items[select.selectedIndex];
    const replacement = entry({ key, rec: recording });
    queue[at()] = replacement;
    open(replacement, { from: now(), play: wanted });
  };
  select.hidden = false;
}

/** Only automatic queue choices use Hold and Avoid. Replay and seeking pick a specific call. */
async function open(one, { from = 0, play = true, says = "", over = false, scan = false } = {}) {
  if (play) mix.start();
  const same = one === current;
  stop();
  const { signal } = run;
  if (!same) {
    states = undefined;
    looping = undefined;
  }
  one.problem = "";
  current = one;
  place = from;
  wanted = play;
  ended = over;
  message = over ? "The end of the queue." : says;
  interrupted = false;
  changed();
  try {
    const why = await learn(one, play); // it can have moved, gone or turned out to be encrypted
    if (signal.aborted) return;
    if (scan && more && play && !why && !allowed(one.info)) return next();
    if (!why && !over) {
      const options = receivers(one, signal);
      if (one.prefer) {
        const choice = await options;
        if (signal.aborted) return;
        one.prefer = false;
        if (choice) {
          const replacement = entry({ key: choice.key, rec: choice.recording });
          queue[at()] = replacement;
          return open(replacement, { from, play, scan });
        }
      }
    }
    if (!play) {
      changed();
      if (!why) await look(one, signal);
    } else if (why) skip(why);
    else if (settings.cleaned) await loadCleaned(one, signal);
    else {
      await look(one, signal);
      if (!signal.aborted) await load("original");
    }
  } catch (error) {
    if (signal.aborted) return;
    if (error.retry === undefined) console.error(error);
    if (play && !loaded) hold(problemWords(error));
  }
}

/** Which of the two sounds there are, for the choice between them. */
async function look(one, signal) {
  const found = await get(path(one, "audio/state"), { recording: itemOf(one).rec }, signal);
  if (signal.aborted) return;
  states = found;
  draw();
}

async function loadCleaned(one, signal) {
  message = "Getting the cleaned sound.";
  draw();
  await look(one, signal);
  if (signal.aborted) return;
  if (states.original.state === "available" && states.cleaned.state === "not_made") {
    message = "Making the cleaned sound. This can take some minutes.";
    draw();
    const made = await clean(one, signal);
    if (signal.aborted) return;
    states = made;
  }
  if (states.cleaned.state === "available") await load("cleaned");
  else await load("original", `This is the original. ${states.cleaned.message || ""}`.trim());
}

async function clean(one, signal) {
  while (!signal.aborted) {
    try {
      return await send("POST", `${path(one, "audio/cleaned")}?${encode({ recording: itemOf(one).rec })}`);
    } catch (error) {
      // It goes on at the server, and the next request joins it. The server has a time limit.
      if (error.code !== "too_slow") return { ...states, cleaned: { state: "failed", message: problemWords(error) } };
    }
  }
  return states;
}

async function load(kind, says = "") {
  const { key, rec } = itemOf(current);
  const { signal } = run;
  const url = `/api/v1/items/${encodeURIComponent(key)}/audio?${encode({ recording: rec, copy: kind === "cleaned" ? kind : undefined })}`;
  copy = kind;
  message = says;
  // Keep native range playback for files too big to decode for the waveform.
  let file;
  if (states[kind].bytes > BIG) message ||= "This call is too long to look for silence.";
  else {
    try {
      const reply = await fetch(url, { signal });
      if (signal.aborted) return;
      if (!reply.ok) return failed();
      file = await reply.blob();
    } catch {
      if (!signal.aborted) hold("The sound could not be loaded.");
      return;
    }
    if (signal.aborted) return;
    source = URL.createObjectURL(file);
  }
  loaded = true;
  audio.dataset.source = url;
  audio.src = source || url;
  audio.currentTime = place;
  sound();
  changed();
  if (file) analyse(file, signal);
}

/** The one place that starts the sound. */
function sound() {
  mix.start();
  other?.pause();
  interrupted = false;
  audio.defaultPlaybackRate = audio.playbackRate = speed();
  audio.play().catch((error) => {
    // A missing file is told by the error event, and a new source stops the play before it.
    if (error.name === "NotAllowedError") hold("Press Play to start.");
  });
}

/** Stop and keep the place. */
function hold(says = "") {
  place = now();
  wanted = false;
  message = says;
  if (loaded && !audio.error) audio.pause();
  else stop();
  changed();
}

function toggle() {
  if (!current) return;
  if (wanted) hold();
  else if (ended) open(queue[0], { scan: true });
  else if (loaded) {
    mix.start();
    resume();
  } else open(current, { from: place });
}

/** Go on with the sound that is here. Since then the call can have gone or turned out to be encrypted. */
async function resume() {
  const { signal } = run;
  try {
    const why = await learn(current, true);
    if (signal.aborted || wanted) return;
    if (why) {
      skip(why);
      return;
    }
    wanted = true;
    message = "";
    sound();
    changed();
  } catch (error) {
    if (!signal.aborted) hold(problemWords(error));
  }
}

function skip(why) {
  current.problem = why;
  toast(`Skipped: ${title(current)}. ${why}`);
  next();
}

function next() {
  const after = queue[at() + 1];
  if (after) open(after, { scan: true });
  else if (more) continueScan();
  else finish();
}

async function continueScan() {
  stop();
  const { signal } = run;
  message = "Looking for more calls.";
  draw();
  try {
    const entries = await more(signal);
    if (signal.aborted) return;
    if (!entries.length) {
      finish();
      return;
    }
    queue.push(...entries);
    open(entries[0], { scan: true });
  } catch (error) {
    if (!signal.aborted) hold(`Play all stopped. ${problemWords(error)}`);
  }
}

function finish() {
  stop();
  wanted = false;
  ended = true;
  place = 0;
  const bad = queue.filter((one) => one.problem).length;
  message = `The end of the queue.${bad ? ` ${plural(bad)} could not be played.` : ""}`;
  changed();
}

/** The sound did not come. A file that has gone is skipped. Storage that is away is not: all would be. */
async function failed() {
  const { signal } = run;
  const one = current;
  place = now();
  try {
    await look(one, signal);
    if (signal.aborted) return;
    const { original, cleaned } = states;
    if (original.retry) hold(original.message);
    else if (original.state !== "available") skip(original.message);
    else if (copy === "cleaned") {
      stop();
      await load("original", `This is the original. ${cleaned.message || "The cleaned sound did not play."}`);
    } else skip("The sound did not play.");
  } catch (error) {
    if (signal.aborted) return;
    if (error.retry === false) skip(error.message);
    else hold(problemWords(error));
  }
}

// ---- Silence

async function analyse(file, signal) {
  try {
    if (file.size > BIG) message ||= "This call is too long to look for silence.";
    else {
      const bytes = await file.arrayBuffer();
      if (signal.aborted) return;
      const made = await new OfflineAudioContext(1, 1, RATE).decodeAudioData(bytes);
      if (signal.aborted) return;
      const wave = measure(made.getChannelData(0), made.sampleRate);
      gaps = wave.gaps;
      paint(wave);
      return;
    }
  } catch {
    if (!signal.aborted) message ||= "The waveform and silence skipping are unavailable for this call.";
  }
  if (!signal.aborted) draw();
}

function moved() {
  if (!loaded) return;
  const t = audio.currentTime;
  const gap = wanted && settings.silence && gaps.find(([from, to]) => t >= from && t < to - 0.05);
  if (gap) audio.currentTime = gap[1];
  keepPlace();
  drawPlace();
  // The browser already throttles timeupdate. Never redraw the whole conversation for a tick.
  document.dispatchEvent(new CustomEvent("viewer:time", { detail: { ...itemOf(current), seconds: audio.currentTime } }));
}

// ---- Choices

const speed = () => (SPEEDS.includes(settings.speed) ? settings.speed : 1);

function changeSpeed(value) {
  keep({ speed: value });
  audio.defaultPlaybackRate = audio.playbackRate = speed();
  $("select", bar.speed).value = speed();
}

function stepSpeed(by) {
  const value = SPEEDS[SPEEDS.indexOf(speed()) + by];
  if (value !== undefined) changeSpeed(value);
}

function seekBy(by) {
  if (Number(bar.seek.max) <= 0) return;
  bar.seek.valueAsNumber = now() + by; // the range clamps to the ends of the call
  bar.seek.dispatchEvent(new Event("input", { bubbles: true }));
}

const canClean = () => !states || ["available", "not_made"].includes(states.cleaned.state);
const selectedCopy = () => loaded ? copy : settings.cleaned ? "cleaned" : "original";
const previous = () => { if (at() > 0) open(queue[at() - 1]); };
const canNext = () => at() < queue.length - 1 || Boolean(more && !ended);

function choose(cleaned) {
  keep({ cleaned });
  if (loaded && copy === (cleaned ? "cleaned" : "original")) draw();
  else if (current && !ended) open(current, { from: now(), play: wanted });
  else draw();
}

// ---- The queue

/** Put something else in the place of the queue. Undo brings the old one back, stopped. */
function swap(calls, says) {
  const old = { queue, current, ended, more, from: now() };
  queue = calls;
  more = undefined;
  if (!says) return;
  toast(says, { label: "Undo", run: () => {
    queue = old.queue;
    more = old.more;
    open(old.current, { from: old.from, play: false, over: old.ended });
  } }, { queueUndo: true });
}

function close() {
  swap([], "The queue was cleared.");
  stop();
  current = undefined;
  wanted = false;
  changed();
}

function playAll({ calls, start = 0, prefer = false, more: read }) {
  if (!calls.length) return;
  const made = calls.map((one) => entry(one, one.t ? { t: one.t, seconds: one.seconds, speaker: { value: one.who } } : undefined));
  if (prefer) for (const one of made) one.prefer = true;
  const lost = !ended && queue.some((one) => !made.some((each) => nameOf(itemOf(each)) === nameOf(itemOf(one))));
  swap(made, lost && "This took the place of your queue.");
  more = read && (async (signal) => (await read(signal)).map((item) => ({ ...entry(item), prefer })));
  open(made[start] || made[0], { scan: true });
}

function move(one, to) {
  queue.splice(queue.indexOf(one), 1);
  queue.splice(to, 0, one);
  changed();
}

function playNext(one) {
  if (ended) {
    move(one, queue.length);
    open(one, { play: false });
    return;
  }
  const from = queue.indexOf(one);
  move(one, from < at() ? at() : at() + 1);
}

function remove(one) {
  const from = queue.indexOf(one);
  queue.splice(from, 1);
  if (one === current) {
    if (!queue.length) {
      stop();
      current = undefined;
      more = undefined;
      wanted = false;
    } else if (queue[from] && !ended) open(queue[from], { play: wanted, scan: true });
    else {
      current = queue.at(-1);
      finish();
    }
  }
  changed();
  if (list) ($$("[data-name=remove]", list)[Math.min(from, queue.length - 1)] || $("button", list.closest("dialog"))).focus();
}

const queued = (one) => queue.find((each) => nameOf(itemOf(each)) === nameOf(itemOf(one)));
const removablePlayed = (one) => hasPlayed(itemOf(one)) && (one !== current || !wanted);

function clearPlayed() {
  const after = queue.slice(at() + 1).find((one) => !removablePlayed(one));
  queue = queue.filter((one) => !removablePlayed(one));
  if (queue.includes(current)) return changed();
  if (queue.length) return open(after || queue[0], { play: false });
  stop();
  current = undefined;
  more = undefined;
  changed();
}

async function sortQueue(signal) {
  const before = queue;
  try {
    for (const one of [...before]) {
      if (signal.aborted || queue !== before) return;
      if (!one.info?.t) await learn(one);
    }
    if (signal.aborted || queue !== before) return;
    const timestamp = (one) => Date.parse(one.info?.t);
    queue.sort((a, b) => {
      const first = timestamp(a), second = timestamp(b);
      if (Number.isNaN(first)) return Number.isNaN(second) ? 0 : 1;
      if (Number.isNaN(second)) return -1;
      return sortOrder * (first - second);
    });
    sortOrder *= -1;
    changed();
  } catch (error) {
    if (!signal.aborted) toast(`Not sorted. ${problemWords(error)}`);
  }
}

function saveQueue(box) {
  const selected = [...queue]; // The rest of Play all is not in the queue yet.
  box.close();
  edit({ title: "Save queue as collection", body: nameField(""), onSave: async ({ name }) => {
    const items = new Map();
    for (const one of selected) {
      if (!itemOf(one).rec) await learn(one);
      const { key, rec: recording } = itemOf(one);
      if (!recording) throw new Error("A call needs a recording before it can be saved.");
      items.set(nameOf({ key, recording }), { key, recording, evidence: "", verified: null });
    }
    if (items.size > 500) throw new Error("A collection holds at most 500 items. Remove some calls from the queue.");
    go(collectionLink(await saveBook({ name, items: [...items.values()] })));
  } });
}

function append(calls) {
  const idle = !current || ended;
  queue.push(...calls);
  if (idle && calls.length) open(calls[0], { play: false });
  else changed();
}

/** Add calls to the end of the queue, in time order. It asks about those that are in it already. */
export async function add(items) {
  let made = items.map((one) => entry(one));
  try {
    for (const one of made) await learn(one);
  } catch (error) {
    toast(`Nothing was added. ${problemWords(error)}`);
    return;
  }
  const without = made.filter((one) => one.problem);
  const selected = new Map(made.filter((one) => !one.problem).map((one) => [nameOf(itemOf(one)), one]));
  made = [...selected.values()];
  made.sort((a, b) => Date.parse(a.info.t) - Date.parse(b.info.t));
  const left = without.length ? ` ${without.length === 1 ? `One was left out. ${without[0].problem}` : `${plural(without.length)} without sound were left out.`}` : "";
  const say = (n) => toast(`${n ? `Added ${plural(n)} to the queue.` : "Nothing was added."}${left}`);
  const twice = made.filter(queued);
  if (!twice.length) {
    append(made);
    say(made.length);
    return;
  }
  const answer = (label, act, main) => button(label, () => {
    box.close();
    act();
  }, { cls: main ? "main" : "" });
  const fresh = () => made.filter((one) => !queued(one)); // the queue can change while this is open
  const leave = () => {
    const more = fresh();
    append(more);
    say(more.length);
  };
  const again = () => {
    append(made);
    say(made.length);
  };
  const end = () => {
    // Move the playing entry itself, so the sound, the queue and the saved place still agree.
    const active = current && selected.get(nameOf(itemOf(current)));
    queue = queue.filter((one) => !selected.has(nameOf(itemOf(one))));
    append(made.map((one) => one === active ? current : one));
    toast(`Moved to the end of the queue.${left}`);
  };
  const which = made.length === 1 ? `${title(made[0])} is in the queue already.` : `${count(twice.length)} of these ${plural(made.length)} ${twice.length === 1 ? "is" : "are"} in the queue already.`;
  const first = answer(made.length > twice.length ? "Add only the others" : "Leave it as it is", leave, true);
  const box = inform("Already in the queue", h("p", {}, which),
    h("div", { class: "acts" }, first, answer("Add again", again), answer("Move to the end", end)));
  first.focus();
}

// ---- What other parts can see

/** Whether this call, {key, recording}, is the one that plays, and why it could not be played. */
export function heard(call) {
  const mine = (one) => nameOf(itemOf(one)) === nameOf(call);
  return { now: Boolean(current) && !ended && mine(current), problem: queue.find((one) => one.problem && mine(one))?.problem };
}

/** Seek a timed turn without replacing the rest of the queue when it is already there. */
export function seekTurn(call, seconds) {
  const item = { key: call.key, rec: call.recording };
  if (heard(call).now) {
    place = seconds;
    if (loaded) audio.currentTime = seconds;
    if (!wanted) toggle();
    return;
  }
  let one = queued(item);
  if (!one) {
    one = entry(item, call);
    queue.splice(at() + 1, 0, one);
  }
  one.prefer = false; // This phrase belongs to this specific reception.
  open(one, { from: seconds });
}

function keepPlace() {
  try {
    sessionStorage.setItem(PLACE, JSON.stringify({ at: at(), from: now(), ended }));
  } catch {
    // It cannot be resumed after a reload.
  }
}

function changed() {
  try {
    sessionStorage.setItem(LIST, JSON.stringify(queue.map(({ key, rec }) => ({ key, rec }))));
  } catch {
    // The same.
  }
  keepPlace();
  draw();
  drawQueue();
  const tells = JSON.stringify([ended, current?.id, queue.map((one) => [one.id, one.problem])]);
  if (tells === told) return;
  told = tells;
  document.dispatchEvent(new CustomEvent("viewer:playing"));
}

function restore() {
  try {
    const calls = JSON.parse(sessionStorage.getItem(LIST)) || [];
    const { at: index, from, ended: over } = JSON.parse(sessionStorage.getItem(PLACE)) || {};
    queue = calls.filter(({ key, rec }) => typeof key === "string" && typeof rec === "string").map((one) => entry(one));
    const one = queue[index] || queue[0];
    if (!one) return;
    const start = !over && from > 0 ? Number(from) : 0;
    open(one, { from: start, play: false, over, says: !start ? "" : `Stopped when the page was loaded again. Resume at ${clock(start)}.` });
  } catch {
    queue = []; // it was damaged
  }
}

// ---- The bar

/** A button that stays in reach of the keyboard when it does nothing, so that the focus is not lost. */
function act(label, press, { off, ...more } = {}) {
  const made = button(label, () => made.getAttribute("aria-disabled") !== "true" && press(), more);
  turn(made, !off);
  return made;
}
const turn = (made, on) => made.setAttribute("aria-disabled", String(!on));

function remember() {
  if (!loaded || audio.paused) return;
  const item = itemOf(current);
  markPlayed(item);
  const index = recent.findIndex((one) => nameOf(one) === nameOf(item));
  if (index >= 0) recent.splice(index, 1);
  recent.unshift({ ...item, label: title(current) });
  if (recent.length > 5) recent.pop();
  turn(bar.replay, true);
  if (navigator.mediaSession && window.MediaMetadata) {
    navigator.mediaSession.metadata = new MediaMetadata({ title: fullTitle(current), artist: "Calls" });
  }
}

async function refreshNames() {
  if (!current && !queue.length) return;
  try {
    const { names = [] } = await get("/edits/names", {});
    const exact = new Map(names.map((one) => [one.id, one.name]));
    const plain = new Map(names.filter((one) => !one.network).map((one) => [`${one.scheme}\0${one.value}`, one.name]));
    const apply = (who) => {
      if (!who) return;
      who.name = exact.get(who.id) ?? plain.get(`${who.scheme}\0${who.value}`) ?? null;
    };
    for (const call of known.values()) { apply(call.speaker); apply(call.to); }
    for (const one of queue) if (one.info) { apply(one.info.speaker); apply(one.info.to); }
    draw();
    drawQueue();
    if (current && loaded && navigator.mediaSession && window.MediaMetadata) {
      navigator.mediaSession.metadata = new MediaMetadata({ title: fullTitle(current), artist: "Calls" });
    }
  } catch {
    // A name refresh failure leaves the last shown labels in place.
  }
}

function replay() {
  const box = inform("Replay Last", ...recent.map((item) => button(item.label, () => {
    box.close();
    const existing = queued(item);
    if (existing) {
      existing.prefer = false;
      open(existing);
    } else {
      const one = entry(item);
      queue.splice(at() + 1, 0, one);
      open(one);
    }
  })));
}

/** Capture the link when the dialog opens, not after the next call starts. */
function controls() {
  if (!loaded) return mix.show();
  const one = current;
  const t = now().toFixed(2);
  const href = link("calls", { item: itemOf(one), filters: { mode: "exact", t } });
  const repeat = button("Loop this call", () => {
    looping = looping === one ? undefined : one;
    repeat.setAttribute("aria-pressed", String(looping === one));
  }, { pressed: looping === one });
  run.signal.addEventListener("abort", () => { repeat.disabled = true; }, { once: true });
  mix.show(h("div", { class: "acts" }, repeat,
    h("a", { class: "btn", href: audio.dataset.source, download: "call.mp3" }, "Download MP3"),
    h("a", { class: "btn", href }, `Link at ${clock(t)}`)));
}

function build(box) {
  const part = {
    prev: act("", previous, { cls: "icon", icon: "prev", aria: "Previous call" }),
    play: h("button", { type: "button", class: "btn icon main", id: "player-play", on: { click: toggle } }),
    next: act("", next, { cls: "icon", icon: "next", aria: "Next call" }),
    title: h("button", { type: "button", class: "player-title", "data-tip": "Open this call", on: { click: () => openCall(itemOf(current)) } }),
    says: h("p", { class: "small quiet", role: "status" }),
    seek: h("input", { type: "range", min: "0", step: "0.01", "aria-label": "Place in the call", on: { keydown: scrub, input: ({ target }) => {
      if (loaded) audio.currentTime = target.value;
      place = Number(target.value);
      if (!wanted) message = "";
      if (ended) {
        ended = false;
        changed();
      } else {
        keepPlace();
        if (wanted) drawPlace();
        else draw();
      }
    } } }),
    time: h("span", { class: "num small" }),
    speed: field("Speed", { value: speed(), options: SPEEDS.map((v) => [v, `${v}×`]), on: { change: ({ target }) => {
      changeSpeed(Number(target.value));
    } } }),
    silence: button("Skip silence", () => {
      keep({ silence: !settings.silence });
      moved();
      draw();
    }, { cls: "small", pressed: settings.silence }),
    replay: act("Replay Last", replay, { cls: "small", off: true }),
    scan: scanner(() => more && !ended && current?.info?.key && current.info, next),
    receiver: h("select", { "aria-label": "Switch reception", hidden: true }),
    original: button("Original", () => choose(false), { cls: "small" }),
    cleaned: act("Cleaned", () => choose(true), { cls: "small" }),
    why: h("p", { class: "small quiet", id: "player-why" }),
    download: h("a", { class: "btn small", download: "call.mp3", hidden: true }, "Download MP3"),
    count: button("Queue", showQueue, { cls: "small", name: "queue" }),
    close: button("", close, { cls: "icon", icon: "x", aria: "Clear the queue and close the player" }),
    words: h("p", { class: "player-words", tabindex: "0", role: "group", "aria-label": "Words of this call" }),
  };
  part.cleaned.setAttribute("aria-describedby", "player-why");
  box.append(audio, part.prev, part.play, part.next, h("div", { class: "player-what" }, part.title, part.says),
    h("div", { class: "player-wave" }, h("canvas", { "aria-hidden": "true" }), part.seek),
    part.time, part.speed, part.silence,
    h("div", { class: "seg", role: "group", "aria-label": "Sound" }, part.original, part.cleaned), part.count, part.close,
    h("div", { class: "player-more" }, mix.node, part.download, button("Audio controls", controls, { cls: "small" }), part.replay, part.receiver, part.scan.node, part.words, part.why));
  return { box, ...part };
}

function draw() {
  bar.box.hidden = !current;
  command("play", current && toggle);
  command("player-next", current && canNext() && next);
  command("player-previous", current && at() > 0 && previous);
  command("player-seek-back", current && (() => seekBy(-5)));
  command("player-seek-forward", current && (() => seekBy(5)));
  command("player-mute", current && mix.toggleMute);
  command("player-slower", current && (() => stepSpeed(-1)));
  command("player-faster", current && (() => stepSpeed(1)));
  const can = canClean();
  const mine = selectedCopy();
  command("player-cleaned", current && (mine === "cleaned" || can) && (() => choose(mine !== "cleaned")));
  if (!current) return;
  const label = wanted ? "Pause" : ended ? "Play from the start" : now() > 0 ? "Resume" : "Play";
  if (bar.play.getAttribute("aria-label") !== label) {
    bar.play.setAttribute("aria-label", label);
    bar.play.dataset.tip = label;
    bar.play.replaceChildren(icon(wanted ? "pause" : "play"));
  }
  const n = `${count(at() + 1)} of ${count(queue.length)}`;
  turn(bar.prev, at() > 0);
  turn(bar.next, canNext());
  bar.download.hidden = !loaded;
  if (loaded) bar.download.href = audio.dataset.source;
  else bar.download.removeAttribute("href");
  bar.scan.draw();
  bar.title.textContent = fullTitle(current);
  const says = message || `${wanted ? loaded ? "Playing" : "Loading" : "Paused"} ${n}`;
  if (bar.says.textContent !== says) bar.says.textContent = says;
  $("span", bar.count).textContent = `Queue: ${n}`;
  bar.silence.setAttribute("aria-pressed", String(Boolean(settings.silence)));
  for (const name of ["original", "cleaned"]) bar[name].setAttribute("aria-pressed", String(name === mine));
  turn(bar.cleaned, can);
  const why = can ? "" : `Cleaned sound is not available. ${states.cleaned.message}`;
  bar.why.textContent = message.includes(states?.cleaned.message) ? "" : why;
  drawWords();
  drawPlace();
}

// Keep fine pointer positioning and the native Home and End keys.
function scrub(event) {
  if (event.defaultPrevented || event.isComposing || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
  const by = { ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5 }[event.key];
  if (!by) return;
  event.preventDefault();
  seekBy(by);
}

/** The parts of the text with their times, or null when they are not known for all of it. */
function timed({ segments }) {
  const good = segments?.length && segments.every(({ start, end }, i) =>
    Number.isFinite(start) && Number.isFinite(end) && start < end && (!i || start >= segments[i - 1].start));
  return good ? segments : null;
}

function seekWord(start) {
  if (!current) return;
  place = start;
  if (loaded) audio.currentTime = start;
  if (!wanted) {
    ended = false;
    toggle();
  } else if (loaded) drawPlace();
}

function drawWords() {
  const said = current.info?.transcript;
  const show = said?.state === "done" && !current.info.encrypted;
  bar.words.hidden = !show;
  if (bar.said === said) return;
  bar.said = said;
  bar.parts = show && timed(said) || [];
  bar.words.replaceChildren(...(bar.parts.length
    ? bar.parts.flatMap(({ start, text }) => [
      button(text, () => seekWord(start), { cls: "link small", tip: `Play from ${seconds(start)}` }), " "])
    : [show ? said.text : ""]));
}

function drawPlace() {
  const t = now();
  const length = loaded && Number.isFinite(audio.duration) ? audio.duration : current.info?.seconds || 0;
  bar.seek.max = Math.max(length, t);
  bar.seek.value = t;
  bar.seek.setAttribute("aria-valuetext", `${clock(t)} of ${clock(length)}`);
  bar.time.textContent = `${clock(t)} / ${clock(length)}`;
  paint(undefined, length > 0 ? Math.min(1, Math.max(0, t / length)) : 0);
  const line = ended ? -1 : bar.parts.findLastIndex(({ start, end }) => t >= start && t < end);
  $$("button", bar.words).forEach((part, i) => {
    if ((i === line) === part.hasAttribute("aria-current")) return;
    if (i !== line) {
      part.removeAttribute("aria-current");
      return;
    }
    part.setAttribute("aria-current", "true");
    bar.words.scrollTop = part.offsetTop - bar.words.offsetTop;
  });
}

// ---- The queue as a list

function row(one) {
  const { info } = one;
  const mine = one === current;
  const i = queue.indexOf(one);
  const name = title(one);
  const playing = mine && wanted;
  const old = i < at() || ended;
  const press = mine && !ended ? toggle : () => open(one);
  const verb = playing ? "Pause" : mine && !ended ? now() > 0 ? "Resume" : "Play" : old ? "Play again" : "Play now";
  const source = info?.key && [info.receiver && `heard by ${info.receiver}`, info.freq_hz !== null && mhz(info.freq_hz), info.title].filter(Boolean).join(", ");
  return h("li", { "data-key": one.id, "aria-current": mine && !ended && "true" },
    button("", press, { cls: "icon", icon: playing ? "pause" : "play", name: "play", aria: `${verb}: ${name}`, tip: verb }),
    h("div", { class: "line" }, h("b", {}, name),
      details(one) && h("span", { class: "queue-detail quiet small" }, details(one)),
      h("span", { class: "quiet small" }, [info?.t && date(info.t), info && seconds(info.seconds), source].filter(Boolean).join(", ")),
      hasPlayed(itemOf(one)) && badge("Played", { tone: "good", icon: "check" }),
      one.problem && badge(`No sound: ${one.problem}`, { icon: "warn", tone: "bad" }),
      info?.copyLabel && badge(info.copyLabel, { icon: "call" }),
      queue.some((each) => each !== one && nameOf(itemOf(each)) === nameOf(itemOf(one))) && badge("In the queue more than once", { icon: "warn" })),
    h("div", { class: "queue-acts" },
      act("Play next", () => playNext(one), { cls: "small", name: "next", aria: `Play next: ${name}`, off: mine }),
      act("Up", () => move(one, i - 1), { cls: "small", name: "up", aria: `Move up: ${name}`, off: i === 0 }),
      act("Down", () => move(one, i + 1), { cls: "small", name: "down", aria: `Move down: ${name}`, off: i === queue.length - 1 }),
      button("Remove", () => remove(one), { cls: "small", name: "remove", aria: `Remove: ${name}` })));
}

function drawQueue() {
  if (!list) return;
  turn(queueTools.clear, queue.some(removablePlayed));
  turn(queueTools.sort, queue.length > 1);
  turn(queueTools.save, queue.length > 0);
  redraw(() => list.replaceChildren(...(queue.length ? queue.map(row) : [h("li", { class: "quiet" }, "The queue is empty.")])));
}

function showQueue() {
  list = h("ol", { class: "queue", "aria-label": "Calls in the queue" });
  const closed = new AbortController();
  let sorting = false;
  const sort = act("Sort", async () => {
    if (sorting) return;
    sorting = true;
    try { await sortQueue(closed.signal); } finally { sorting = false; }
  }, { cls: "small", tip: "Sort by time; press again to reverse" });
  const clear = act("Clear played", clearPlayed, { cls: "small" });
  const save = act("Save queue as collection", () => saveQueue(box), { cls: "small" });
  queueTools = { sort, clear, save };
  const box = inform("Queue", h("div", { class: "acts" }, sort, clear, save), list);
  box.classList.add("wide");
  box.addEventListener("close", () => {
    if (queueTools?.save === save) list = queueTools = undefined;
    closed.abort();
  });
  drawQueue();
  fillQueue(closed.signal);
}

/** Say who each call is from, and look whether the next files are still there. */
async function fillQueue(signal) {
  const ahead = queue.slice(Math.max(0, at()), at() + LOOK_AHEAD);
  try {
    for (const one of [...queue]) {
      if (signal.aborted) return;
      if (one.info?.key || !queue.includes(one)) continue;
      await learn(one);
      drawQueue();
    }
    for (const one of ahead) {
      if (one.problem || (one === current && loaded)) continue;
      const { original } = await get(path(one, "audio/state"), { recording: itemOf(one).rec }, signal);
      if (original.state === "available" || original.retry) continue;
      one.problem = original.message;
      drawQueue();
    }
  } catch (error) {
    if (!signal.aborted) toast(`The queue is not complete. ${problemWords(error)}`);
  }
}

export default {
  start(box) {
    styles("core/player.css");
    const publishHeight = () => {
      document.documentElement.style.setProperty("--player-height", `${box.offsetHeight}px`);
    };
    // Wrapping changes the dock before scroll and focus work in the first resized frame.
    addEventListener("resize", publishHeight);
    new ResizeObserver(publishHeight).observe(box, { box: "border-box" });
    audio = h("audio", { preload: "auto" });
    mix = mixer(audio);
    bar = build(box);
    paint = waveform($("canvas", box));
    audio.addEventListener("playing", remember);
    bar.parts = [];
    audio.addEventListener("timeupdate", moved);
    audio.addEventListener("durationchange", () => current && drawPlace());
    // An event can come late, when the next call is there already. So each looks at how it is now.
    audio.addEventListener("ended", () => {
      if (!loaded || !audio.ended) return;
      if (current !== looping) return next();
      audio.currentTime = 0;
      wanted = false;
      resume(); // recheck whether the call may still play, without fetching the file again
    });
    audio.addEventListener("error", () => loaded && audio.error && failed());
    audio.addEventListener("pause", () => loaded && wanted && audio.paused && !audio.ended && !audio.error && hold());
    audio.addEventListener("play", () => { // a key of the keyboard can start it without this page
      if (!loaded || wanted || audio.paused) return;
      audio.pause();
      toggle();
    });
    document.addEventListener("viewer:heard", drawQueue);
    editEvents.addEventListener("edited", refreshNames);
    document.addEventListener("viewer:play", (event) => {
      event.preventDefault();
      playAll(event.detail);
    });
    document.addEventListener("play", ({ target }) => {
      if (target === audio || target === other) return;
      other = target;
      if (wanted) {
        hold("Paused, because other sound is playing.");
        interrupted = true;
      }
      const gone = () => {
        if (other !== target) return;
        other = undefined;
        if (!interrupted) return;
        interrupted = false;
        message = `The other sound has stopped. Resume at ${clock(now())}.`;
        draw();
        toast("The other sound has stopped.", { label: "Resume", run: () => wanted || toggle() });
      };
      for (const type of ["pause", "error", "emptied"]) target.addEventListener(type, gone, { once: true });
    }, true); // these events do not bubble
    $("#zone").addEventListener("change", () => {
      draw();
      drawQueue();
    });
    draw();
    restore();
  },
};
