// Calls: the shared result list with only calls in it, and the filters that calls have. A result opens
// beside the list with its whole conversation, which panel/conversation.js draws and plays.
import { change, link } from "../core/address.js";
import { get } from "../core/api.js";
import { conversations } from "../core/conversations.js";
import { h } from "../core/dom.js";
import { saveSearch } from "../core/editing.js";
import { redraw } from "../core/focus.js";
import { count, mhz } from "../core/format.js";
import { statusName, systemName } from "../core/names.js";
import { button, check, choice, field, fieldErrors } from "../core/parts.js";
import { keep as saveSettings, settings } from "../core/settings.js";
import { playAllButton, playedMarker, readingList } from "../core/player-scan.js";
import { firstPage, question, resultList } from "../core/results.js";
import { completeQuery } from "../core/search-complete.js";
import { full } from "../core/time.js";
import { QUALITY_NOTE } from "../panel/shared/transcript-quality.js";
import { voiceSettings } from "../panel/shared/voices.js";
import { band, ticks, times } from "./search.js";
import { CALL_GROUPS, groupedCalls } from "./shared/call-groups.js";
import { SPEECH_PATH, hasSpeech, speechAudio, speechConflict, speechControls, speechLabel, speechScope } from "./shared/speech.js";

const callFilters = (filters) => hasSpeech(filters) ? {} : { kind: "call", call_visibility: filters.call_visibility || "visible" };
const STATUS = [["", "Any"], ...["audio", "encrypted-skip", "failed"].map((value) => [value, statusName(value)])];
const PROTECTION = [["", "Any"], ["clear", "Clear"], ["default_key", "Default key"], ["obfuscated", "De-whitened"],
  ["scrambled", "Scrambled"], ["access_restricted", "Access restricted"], ["encrypted", "Encrypted"]];
const COLOURS = Array.from({ length: 16 }, (_, code) => [String(code), String(code)]);
const ORDERS = [["newest", "Newest"], ["oldest", "Oldest"], ["longest", "Longest audio"],
  ["shortest", "Shortest audio"], ["most_calls", "Most calls"]];

const views = new WeakMap(); // the list of each view, for leave() and resume()
let handed; // the first page that was asked for before the address changed: {href, reply}

const one = (filters, name) => filters[name]?.[0] ?? "";

/** Whether the canonical filter can include this type. Unrelated conditions do not decide it. */
function allowsType(filter, type) {
  return (!filter.types?.length || filter.types.includes(type)) && !filter.exclude_types?.includes(type) &&
    (!filter.any_of || filter.any_of.some((part) => allowsType(part, type))) &&
    (!filter.all_of || filter.all_of.every((part) => allowsType(part, type)));
}

function channelOptions(channels, scope) {
  return (channels || [])
    .filter(({ types }) => types.some(({ kind, type }) => kind === "call" && allowsType(scope, type)))
    .map((row) => {
      const calls = row.types.filter(({ kind }) => kind === "call");
      const modes = calls.map(({ type }) => type).filter(Boolean).join("/");
      const events = calls.reduce((n, one) => n + Number(one.events || 0), 0);
      const label = [row.channel_name, mhz(row.freq_hz), modes,
        events ? `${count(events)} ${events === 1 ? "call" : "calls"}` : null].filter(Boolean).join(" · ");
      return { hz: String(row.freq_hz), label };
    });
}

function singleChannel(filters, scope, channels, open, retry) {
  const given = filters.freq?.length === 1 && /^(\d+)(?:~0)?$/.exec(filters.freq[0]);
  const value = given ? String(Number(given[1])) : "";
  const options = channelOptions(channels, scope);
  if (value && !options.some(({ hz }) => hz === value)) options.unshift({ hz: value, label: mhz(Number(value)) });
  const current = options.find(({ hz }) => hz === value);
  const input = h("input", { id: "c-channel", name: "channel", type: "search", list: "c-channel-list",
    value: current ? current.label : value, disabled: !options.length, autocomplete: "off",
    "aria-label": "Single channel",
    placeholder: filters.freq?.length && !value ? "Range or tolerance in use" : "Search a channel by name or frequency",
    on: {
      change: ({ target }) => commit(target),
      keydown: (event) => { if (event.key === "Enter") { event.preventDefault(); commit(event.target); } },
    } });
  const list = h("datalist", { id: "c-channel-list" },
    options.map(({ hz, label }) => h("option", { value: hz }, label)));
  function commit(target) {
    const text = target.value.trim();
    if (!text) return open((now) => ({ ...now, freq: "" }));
    const exact = options.find(({ hz }) => hz === text);
    const named = exact || options.find(({ label }) => label.toLowerCase() === text.toLowerCase()) ||
      options.find(({ label }) => label.toLowerCase().includes(text.toLowerCase()));
    const hz = exact ? exact.hz : named ? named.hz : /^\d+(?:~\d+)?$/.test(text) ? text : "";
    if (hz) open((now) => ({ ...now, freq: hz }));
    else target.value = current ? current.label : value;
  }
  return [
    h("label", { class: "fld" }, h("span", {}, "Single channel"), input, list,
      h("small", {}, "Choose a recorded frequency exactly. Use the range boxes for unlisted channels.")),
    retry && h("p", { class: "quiet small" }, "Recorded channels did not load. ", button("Load channels", retry, { cls: "link" })),
  ];
}

function accessControls(filters, open, choices) {
  const values = (name) => (choices?.access?.[name] || []).map(({ value }) => String(value));
  const make = (name, label) => {
    const id = `c-field.${name}`;
    const node = field(label, { name: `field.${name}`, id, value: one(filters, `field.${name}`),
      autocomplete: "off" });
    const input = node.querySelector("input");
    input.setAttribute("list", `${id}-list`);
    const datalist = h("datalist", { id: `${id}-list` }, values(name).map((value) => h("option", { value })));
    node.append(datalist);
    return { node, input, datalist };
  };
  const ran = make("ran", "RAN");
  const nac = make("nac", "NAC");
  const network = make("network", "Network");
  const set = form((data, say) => {
    const changed = {};
    const checks = [
      ["ran", ran, (v) => /^\d{1,4}$/.test(v) && Number(v) <= 1023, "Enter a RAN from 0 to 1023."],
      ["nac", nac, (v) => /^\d{1,4}$/.test(v) && Number(v) <= 4095, "Enter a NAC from 0 to 4095."],
      ["network", network, (v) => v.length <= 60 && !v.includes("\0"), "Enter a network of up to 60 characters."],
    ];
    for (const [name, control, valid, message] of checks) {
      const value = data.get(`field.${name}`).trim();
      if (value === one(filters, `field.${name}`)) continue;
      if (value && !valid(value)) return say(message, control.input);
      changed[`field.${name}`] = value;
    }
    if (Object.keys(changed).length) open((now) => ({ ...now, ...changed }));
  }, ran.node, nac.node, network.node,
  h("button", { class: "btn small", id: "c-access-apply" }, "Apply access codes"));
  return {
    node: h("details", { class: "call-access-controls",
      open: ["ran", "nac", "network"].some((name) => one(filters, `field.${name}`)) },
      h("summary", { id: "c-access" }, "Access codes"), set),
    datalists: { ran: ran.datalist, nac: nac.datalist, network: network.datalist },
  };
}

/** Replay the search address, since the saved search reader and alert editor both use it. */
function matchingCalls(filters, canonical) {
  if (canonical?.kinds?.length !== 1 || canonical.kinds[0] !== "call" || !canonical.call_visibility) return null;
  // Keep q verbatim: flattening read or the canonical tree would lose alternatives, exclusions,
  // geographical conditions, and typed field operators. The reader runs the same search parser.
  return { ...filters, kind: canonical.kinds, call_visibility: [canonical.call_visibility],
    ...(canonical.mode && { mode: [canonical.mode] }),
    ...(filters.from && canonical.from && { from: [canonical.from] }),
    ...(filters.to && canonical.to && { to: [canonical.to] }) };
}

/** A list to choose one value from. A value of the address that is not in it is shown too. */
function pick(label, name, options, filters, open) {
  const value = one(filters, name);
  const every = options.some(([v]) => v === value) ? options : [...options, [value, name === "field.status" ? statusName(value) : value]];
  return field(label, { name, id: `c-${name}`, value, options: every, on: { change: ({ target }) => open((now) => ({ ...now, [name]: target.value })) } });
}

function form(submit, ...parts) {
  const problem = h("p", { class: "problem", role: "alert", hidden: true });
  const errors = fieldErrors(problem);
  const send = (event) => {
    event.preventDefault();
    errors.clear();
    submit(new FormData(event.target), errors.show);
  };
  return h("form", { on: { submit: send, input: errors.edited } }, parts, problem);
}

function lengths(filters, open) {
  const [, low = "", high = ""] = /^([\d.]*)\.\.([\d.]*)$/.exec(one(filters, "length")) || [];
  const edge = (name, label, value) =>
    h("input", { name, id: `c-${name}`, inputmode: "decimal", placeholder: label, "aria-label": `Length ${label.toLowerCase()}, in seconds`, autocomplete: "off", value });
  const start = edge("shortest", "From", low), end = edge("longest", "Below", high);
  return form((data, say) => {
    const inputs = [start, end];
    const values = inputs.map(({ name }) => data.get(name).trim().replace(",", "."));
    const invalid = inputs.filter((_, i) => values[i] && !/^\d+(\.\d+)?$/.test(values[i]));
    if (invalid.length) return say("Write the length as a number of seconds.", ...invalid);
    const [from, to] = values;
    if (from && to && Number(from) >= Number(to)) return say("The first length must be the shorter one.", start, end);
    return open((now) => ({ ...now, length: from || to ? `${from}..${to}` : "" }));
  }, h("fieldset", {}, h("legend", {}, "Length (seconds)"),
    h("div", { class: "pair" }, start, end, h("button", { class: "btn small", id: "c-length" }, "Set"))));
}

// These are the evidence values published by CallMetadata, not encryption states.
const PRIVACY_EVIDENCE = ["EMB indication", "PI header", "terminator LC", "embedded LC",
  "voice LC header", "decoder event", "clear copy", "encrypted copy", "stored clear copy"];

function evidenceControls(filters, open) {
  const tone = "field.ctcss_hz", code = "field.dcs_code", peak = "audio_peak_min", privacy = "field.privacy_evidence";
  const initial = (name) => one(filters, name);
  const number = /^-?(?:\d+(?:\.\d+)?|\.\d+)$/;
  const controls = [
    [tone, "CTCSS tone (Hz)", "decimal", (v) => number.test(v) && Number(v) > 0 && Number(v) < 1000,
      "Enter a CTCSS frequency above 0 and below 1000 Hz."],
    [code, "DCS code", "numeric", (v) => /^[0-7]{3}$/.test(v), "Enter three digits from 0 to 7, including any leading zeros."],
    [peak, "Minimum audio peak (dBFS)", "decimal", (v) => number.test(v) && Number(v) >= -100 && Number(v) <= 0,
      "Enter a minimum audio peak from -100 to 0 dBFS."],
  ];
  const inputs = controls.map(([name, label, inputmode]) => field(label, { name, id: `c-${name}`, inputmode, value: initial(name) }));
  const choices = PRIVACY_EVIDENCE.includes(initial(privacy)) || !initial(privacy) ? PRIVACY_EVIDENCE : [...PRIVACY_EVIDENCE, initial(privacy)];
  const select = field("DMR privacy evidence", { name: privacy, id: `c-${privacy}`, value: initial(privacy),
    options: [["", "Any"], ...choices.map((value) => [value, value])], on: { change: ({ target }) => target.form.requestSubmit() },
  });
  const input = select.querySelector("select");
  const set = form((data, say) => {
    const changed = {};
    for (const [i, [name, , , valid, message]] of controls.entries()) {
      const text = data.get(name).trim();
      if (text === initial(name)) continue;
      const value = name === code ? text : text.replace(",", ".");
      if (value && !valid(value)) return say(message, inputs[i].querySelector("input"));
      changed[name] = value && name === tone ? String(Number(value)) : value;
    }
    // A disabled select contributes nothing. Leave any loaded filter to its chip.
    const selected = data.get(privacy);
    if (selected !== null && selected !== initial(privacy)) changed[privacy] = selected;
    if (Object.keys(changed).length) open((now) => ({ ...now, ...changed }));
  }, inputs, select, h("button", { class: "btn small", id: "c-evidence-apply" }, "Apply call evidence"));
  return {
    node: h("details", { class: "call-evidence-controls", open: [tone, code, peak, privacy].some(initial) },
      h("summary", { id: "c-evidence" }, "Call evidence"), set),
    showDmr(allowed) {
      select.hidden = input.disabled = !allowed;
    },
  };
}

const words = (who) => (who.name ? `${who.name} (${who.value})` : who.value);

/** A choice label, with the network when the identity is scoped so two networks stay distinct. */
const choiceLabel = (who) =>
  `${words(who)} on ${systemName(who.scheme)}${who.network ? ` (${who.network})` : ""}`;

/** A talkgroup or a radio, by its number or its name. One number on two systems is two, so it asks. */
function person(label, name, filters, open, signal) {
  const suggestions = h("datalist", { id: `c-${name}-list` });
  const found = h("div", { class: "found" });
  // The saved choice need not be in the short list of the busiest groups or radios.
  const role = name === "talkgroup" ? "-group" : "-radio";
  const matches = (id) => id.split(":")[0].endsWith(role);
  const current = filters.id?.findLast(matches);
  let value = "";
  if (current) {
    try {
      value = decodeURIComponent(current.split(":")[2] || "");
    } catch {
      // The list reports a malformed address.
    }
  }
  const use = (who) => open((now) => {
    const others = (now.id || []).filter((id) => !matches(id));
    return { ...now, id: who ? [...others, who.id] : others };
  });
  let asked; // {text, say} until its answer is here
  let stop;
  async function look() {
    stop?.abort();
    if (!asked) return;
    stop = new AbortController();
    const mine = AbortSignal.any([stop.signal, signal]);
    const { text, say } = asked;
    try {
      const reply = await get("/calls/choices", { [name]: text }, mine);
      if (mine.aborted) return;
      asked = undefined;
      const all = reply[`${name}s`];
      if (all.length === 1) use(all[0]);
      else if (all.length) found.replaceChildren(...all.map((who) => {
        const label = choiceLabel(who);
        return button(label, () => use(who), { cls: "link", aria: `Use ${label}` });
      }));
      else say(`No call has a ${name} called ${text}.${reply.loading ? " Some recordings are still being read." : ""}`);
    } catch (error) {
      if (mine.aborted) return;
      asked = undefined;
      say(error.retry === undefined ? "This did not work. Try again." : error.message);
    }
  }
  const node = form((data, say) => {
    const text = data.get(name).trim();
    found.replaceChildren();
    asked = text ? { text, say } : undefined;
    look();
    if (!text && current) use();
  }, h("fieldset", {}, h("legend", {}, label),
    h("div", { class: "pair" },
      h("input", { name, value, id: `c-${name}`, list: suggestions.id, "aria-label": `${label}, number or name`, autocomplete: "off" }),
      h("button", { class: "btn small", id: `c-${name}-set`, "aria-label": `Set the ${name}` }, "Set")), suggestions, found));
  const suggest = (list) => suggestions.replaceChildren(...list.map((who) => h("option", { value: who.value }, choiceLabel(who))));
  return { node, suggest, leave: () => stop?.abort(), resume: look };
}

/** Keep literal matches separate from the normal list, its counts and play queue. */
function duringCalls(ctx, initial) {
  const box = h("input", { type: "search", "aria-label": "Words during calls", autocomplete: "off", maxlength: 500, value: initial, required: true });
  const hits = h("div", { "aria-live": "polite", tabindex: "-1" });
  const limit = 50;
  let pending;
  async function find(during, offset = 0, backwards = false) {
    pending?.abort();
    pending = new AbortController();
    const signal = AbortSignal.any([pending.signal, ctx.signal]);
    // Park focus before removing the pager. Only restore it if the user stays here.
    if (hits.contains(document.activeElement)) hits.focus({ preventScroll: true });
    hits.textContent = "Searching…";
    try {
      const { filters } = ctx.address;
      const asked = question({ ...filters, ...callFilters(filters) });
      const page = await get("/calls/conversations", { ...asked, during, offset, limit }, signal);
      if (signal.aborted) return;
      if (page.during !== during) {
        hits.textContent = "Update the viewer to search messages during calls.";
        return;
      }
      const links = page.items.map(({ key, recording, kind, t, text }) => {
        const href = link("calls", { ...ctx.address, filters: { ...filters, during }, item: { key, rec: recording } });
        return h("a", { href }, `${full(t)} · ${kind === "message" ? "Message" : "Transcript"}: ${text}`);
      });
      const back = offset > 0 && button("Previous matches", () => find(during, Math.max(0, offset - limit), true));
      const next = page.next !== null && button("Next matches", () => find(during, page.next));
      hits.replaceChildren(h("p", {}, links.length ? `Conversations matching “${during}”` : "No conversations match."));
      if (links.length) hits.append(h("ul", { class: "call-matches", role: "list" }, links.map((one) => h("li", {}, one))));
      if (back || next) hits.append(h("div", { class: "acts" }, back, next));
      if (document.activeElement === hits) {
        const target = (backwards ? back || next : next || back) || links[0];
        target?.focus();
      }
    } catch (error) {
      if (!signal.aborted) hits.textContent = error.message;
    }
  }
  if (initial) find(initial);
  return h("details", { open: !!initial }, h("summary", {}, "Search transcripts and checked messages"),
    h("p", { class: "quiet small" }, "Find this exact text during clear calls in the current results. The list and play queue below stay unchanged."),
    form(() => find(box.value.trim()), box, h("button", { class: "btn small" }, "Find conversations")), hits);
}

function render(view, ctx) {
  // Neither the playback time nor the joined search belongs to the ordinary result list.
  const initial = one(ctx.address.filters, "during");
  if (ctx.address.filters.t || initial) {
    const { t, during, ...rest } = ctx.address.filters;
    ctx = { ...ctx, filters: rest, address: { ...ctx.address, filters: rest } };
  }
  const { filters } = ctx.address;
  const CALLS = callFilters(filters);
  const typed = (filters.q || []).join(" ").trim();
  const each = ctx.address.tab === "calls"; // one row for each call. Without it, one card for each conversation
  const sort = ctx.address.sort;
  const worklist = speechScope(filters, { rows: each, sort, during: initial });
  const of = each ? worklist?.of : conversations(Object.keys(filters).some((name) => name !== "mode"));
  let next = filters; // what is asked for now, so that a second quick change adds to it
  let nextTab = ctx.address.tab, nextSort = sort;
  let asking; // stops the request for a page that was not opened yet
  let state = "here"; // "asking" for a page that was not opened yet; "gone" when it was opened

  const problem = h("p", { class: "problem live-empty", id: "q-problem", role: "alert" });
  const box = h("input", { id: "q", name: "q", type: "search", value: typed, autocomplete: "off", spellcheck: "false", disabled: Boolean(worklist), "aria-describedby": "q-problem", placeholder: "Words that were said, names, IDs" });
  const wrong = (error) => {
    problem.textContent = error.message;
    box.setAttribute("aria-invalid", "true");
  };

  /** Ask first and change the address then, so that a mistake keeps the results that are here. */
  function open(update, tab = nextTab, order = nextSort) {
    const wanted = update(next);
    const q = String(wanted.q ?? "") === String(next.q ?? "") ? box.value.trim() : String(wanted.q ?? "");
    next = { ...wanted, q: q ? [q] : [] };
    nextTab = tab || undefined;
    nextSort = order;
    ask();
  }

  /** Ask for the first page of "next". */
  async function ask() {
    asking?.abort();
    asking = new AbortController();
    const signal = AbortSignal.any([asking.signal, ctx.signal]);
    state = "asking";
    const q = one(next, "q");
    const to = (given, tab, sort) => link("calls", { ...change(ctx.address, { item: undefined }),
      filters: worklist && initial ? { ...given, during: initial } : given, tab, sort });
    const href = to(next, nextTab, nextSort);
    problem.textContent = "";
    box.removeAttribute("aria-invalid");
    const each = nextTab === "calls";
    const work = speechScope(next, { rows: each, sort: nextSort, during: initial });
    const effective = { ...next, ...callFilters(next) };
    try { work?.ask(effective); }
    catch (error) {
      next = filters;
      nextSort = sort;
      nextTab = ctx.address.tab;
      state = "here";
      wrong(error);
      return;
    }
    const ordered = work || !each ? { path: SPEECH_PATH, sort: nextSort, ask: work?.ask } : undefined;
    const reply = (async () => firstPage(effective, signal, ordered))();
    try {
      await reply;
    } catch (error) {
      if (signal.aborted) return;
      // Only the text is wrong, so all else is as it was.
      if (error.status === 400 && !error.suggest && to({ ...next, q: "" }, nextTab, nextSort) === to({ ...filters, q: "" }, ctx.address.tab, sort)) {
        next = filters;
        state = "here";
        wrong(error);
        return;
      }
    }
    if (signal.aborted) return;
    handed = { href, reply };
    state = "gone";
    const changedSpeech = String(next.speech ?? "") !== String(filters.speech ?? "");
    ctx.go(href, { replace: !changedSpeech && q === typed && nextTab === ctx.address.tab && href !== location.hash });
  }

  const mine = handed?.href === location.hash ? handed.reply : undefined;
  handed = undefined;
  mine?.catch(() => {}); // the list tells about it
  let choices; // the types, talkgroups and radios that there are, once they are here
  let channels;
  let done; // the reply that choices came after. What was stopped or failed is asked for again
  let answer;
  let types, channel, dmr, evidence;
  let receiverBox, tagBox, access;
  let people = [];
  const scope = () => answer?.filter || { types: filters.type };
  function drawDmr() {
    const allowed = allowsType(scope(), "dmr");
    dmr.hidden = !allowed;
    evidence.showDmr(allowed);
  }
  function drawChannels(retry) {
    redraw(() => channel.replaceChildren(...singleChannel(filters, scope(), channels, open, retry)));
  }
  async function chooseChannels(signal) {
    if (channels) return;
    try {
      const reply = await get("/summary/channels", { limit: 1000 }, signal);
      if (signal.aborted) return;
      channels = reply.channels;
      drawChannels();
    } catch (error) {
      if (signal.aborted) return;
      if (error.retry === undefined) console.error(error);
      drawChannels(() => chooseChannels(signal));
    }
  }
  const save = button("Save search", () => {
    saveSearch({ filters: matchingCalls(filters, scope()), sort: null });
  }, { icon: "plus", disabled: true });
  const alert = button("Create alert", () => {
    ctx.go(link("alerts", { tab: "new", filters: matchingCalls(filters, scope()) }));
  }, { icon: "bell", disabled: true });
  const actionNote = h("p", { class: "quiet small", role: "status" });
  function drawActions() {
    const given = matchingCalls(filters, scope());
    // The saved search address does not carry the time zone of a date typed into q.
    const typedTime = answer?.read.some(({ filter }) => filter.from || filter.to || filter.relative);
    alert.disabled = !given || !!initial;
    save.disabled = alert.disabled || !!typedTime;
    actionNote.textContent = initial ? "A search for words during calls cannot be saved or used as an alert. Open the ordinary call list first."
      : typedTime ? "To save this search, use the time filter instead of dates in the search box."
        : !given ? "Run a valid search before saving or creating an alert."
          : each ? "Save and alert actions use the result list's filters, not selected rows."
            : "Save and alert actions use individual calls that match, not whole conversations or their sort order.";
  }
  function answered(reply, signal) {
    answer = reply;
    drawDmr();
    drawActions();
    drawChannels();
    chooseChannels(signal);
    choose(reply, signal);
  }
  const drawTypes = (list) => {
    const labels = new Map(list.map(({ type, title }) => [type, title]));
    for (const type of filters.type || []) {
      if (!labels.has(type)) labels.set(type, answer?.titles[type] || type);
    }
    redraw(() => types.replaceChildren(ticks("Type", "type", [...labels], filters, open)));
  };
  function drawChoices() {
    if (!receiverBox || !tagBox) return;
    const receivers = [["", "Any"], ...(choices?.receivers || []).map(({ receiver }) => [receiver, receiver])];
    const tags = [["", "Any"], ...(choices?.tags || []).map(({ tag }) => [tag, tag])];
    redraw(() => {
      receiverBox.replaceChildren(pick("Receiver", "receiver", receivers, filters, open));
      tagBox.replaceChildren(pick("Tag", "tag", tags, filters, open));
    });
    if (access) {
      for (const [name, datalist] of Object.entries(access.datalists)) {
        datalist.replaceChildren(...(choices?.access?.[name] || []).map(({ value }) => h("option", { value: String(value) })));
      }
    }
  }
  function offer() {
    if (choices) drawTypes(choices.types);
    else if (filters.type) drawTypes([]); // what is chosen shows before the choices are here
    people[0].suggest(choices?.talkgroups || []);
    people[1].suggest(choices?.radios || []);
    drawChoices();
  }
  async function choose(reply, signal) {
    if (worklist) all.disabled = !reply.total;
    if (done === reply) return;
    try {
      choices = await get("/calls/choices", {}, signal);
      done = reply;
      offer();
    } catch (error) {
      if (signal.aborted) return;
      if (error.retry === undefined) console.error(error);
      redraw(() => types.replaceChildren(h("p", { class: "quiet small" }, "The types did not load. "), button("Load the types", () => choose(reply, signal), { cls: "link" })));
    }
  }
  const all = playAllButton(async (after, signal) => {
    const marker = worklist && !after && list.marker();
    if (worklist && !after && !marker) throw new Error("Load the speech worklist before playing it.");
    const url = of?.path || "/search";
    const ask = worklist?.ask || question;
    try {
      const page = await get(url, { ...ask({ ...filters, ...CALLS }), sort: of && sort, after, limit: 50 }, signal);
      worklist?.check(page, marker);
      return { calls: page.items.flatMap(speechAudio), after: page.after };
    } catch (error) {
      if (worklist && !signal.aborted) list.abandon(error);
      throw error;
    }
  }, ctx.signal, Boolean(worklist), { prefer: !worklist });
  const list = resultList(ctx, {
    pauseArrivals: readingList,
    followArrivals: () => Boolean(settings.liveFollow),
    decorate: (row, items, reading) => row.querySelector(".row-sub").append(playedMarker(items, ctx.signal),
      ...(worklist ? [h("span", {}, speechLabel(reading.speech))] : [])),
    scope: worklist,
    fixed: CALLS, first: mine, open, refused: wrong, of, sort: of && sort,
    answered, // the choices come after the rows
  });
  let groupBy = settings.callsGroup || "";
  const grouped = groupedCalls(ctx.signal);
  grouped.watch(list.node);
  // Grouping only applies to conversation cards. Individual call rows have no card class,
  // so rebuilding them as groups would remove every row.
  const grouping = () => (each || worklist ? "" : groupBy);
  grouped.set(grouping());
  const submit = (event) => {
    event.preventDefault();
    open((now) => now);
  };
  const narrow = matchMedia("(max-width: 900px)"); // the filter summary is visible at the same breakpoint
  const summary = h("summary", {}, "Filters");
  const side = h("details", { class: "filters call-filters", "aria-label": "Filters", open: !narrow.matches });
  narrow.addEventListener("change", () => {
    const active = document.activeElement;
    side.open = !narrow.matches || (active !== summary && side.contains(active));
  }, { signal: ctx.signal });
  // Keep a single page scrollbar. A taller filter list must scroll past the header
  // normally so its last controls can be reached even with the player open.
  const bars = ["top", "strip", "player"].map((id) => document.getElementById(id));
  function fit() {
    if (!side.isConnected) return;
    const room = document.documentElement.clientHeight - bars.reduce((n, bar) => n + bar.offsetHeight, 0);
    const fits = side.offsetHeight <= room;
    if (fits === side.classList.contains("fits")) return;
    side.classList.toggle("fits", fits);
    const focused = document.activeElement;
    if (side.contains(focused)) focused.scrollIntoView({ block: "nearest" });
  }
  const size = new ResizeObserver(fit);
  for (const element of [side, ...bars]) size.observe(element);
  window.addEventListener("resize", fit, { signal: ctx.signal });
  ctx.signal.addEventListener("abort", () => size.disconnect(), { once: true });
  const voices = voiceSettings(ctx.signal);
  const order = !each && field("Sort by", { id: "c-sort", value: sort || "newest", options: ORDERS, disabled: Boolean(worklist),
    on: { change: ({ target }) => open((now) => now, nextTab, target.value) },
  });
  const speech = h("div");
  const drawSpeech = () => speech.replaceChildren(speechControls(filters, open, ctx.signal, speechConflict(filters, sort, initial)));
  drawSpeech();
  function soundControls() {
    const sound = ticks("Sound", "has", [["audio", "Has sound"], ["transcript", "Has transcript"]], filters, open);
    if (worklist) sound.querySelector("#f-has-transcript").disabled = true;
    return sound;
  }
  function controls() {
    types = h("div");
    channel = h("div");
    receiverBox = h("div");
    tagBox = h("div");
    access = accessControls(filters, open, choices);
    const favourite = check("Favourite only", {
      id: "c-favourite", checked: (filters.has || []).includes("favourite"),
      on: { change: ({ target }) => open((now) => {
        const others = (now.has || []).filter((value) => value !== "favourite");
        return { ...now, has: target.checked ? [...others, "favourite"] : others };
      }) },
    });
    dmr = h("div", {},
      pick("Slot", "field.slot", [["", "Any"], ["1", "1"], ["2", "2"]], filters, open),
      pick("Colour code", "field.colour", [["", "Any"], ...COLOURS], filters, open));
    evidence = evidenceControls(filters, open);
    drawDmr();
    people = [person("Talkgroup", "talkgroup", filters, open, ctx.signal), person("Radio", "radio", filters, open, ctx.signal)];
    side.replaceChildren(
      summary,
      times(filters, open),
      // Keep the identity controls within reach when the docked detail narrows the page.
      ...people.map((one_) => one_.node),
      channel,
      band(filters, open),
      receiverBox,
      tagBox,
      favourite,
      pick("Status", "field.status", STATUS, filters, open),
      pick("Protection", "protection", PROTECTION, filters, open),
      soundControls(),
      lengths(filters, open),
      dmr,
      access.node,
      types,
      voices,
      evidence.node);
    drawChannels();
    offer();
  }
  controls();
  drawActions();
  const resultsSection = h("section", { class: "calls-results", "aria-label": "Results" }, list.node);
  resultsSection.classList.toggle("compact", Boolean(settings.compact));
  const density = check("Compact rows", {
    id: "c-compact", checked: Boolean(settings.compact),
    on: { change: ({ target }) => {
      resultsSection.classList.toggle("compact", target.checked);
      saveSettings({ compact: target.checked });
    } },
  });
  const groupControl = field("Group by", {
    id: "c-group", value: groupBy, options: CALL_GROUPS, disabled: each || Boolean(worklist),
    on: { change: ({ target }) => {
      groupBy = target.value;
      saveSettings({ callsGroup: groupBy });
      grouped.set(grouping());
    } },
  });
  const liveFollow = check("Live follow", {
    id: "c-live", checked: Boolean(settings.liveFollow),
    on: { change: ({ target }) => saveSettings({ liveFollow: target.checked }) },
  });
  view.append(...ctx.head("Calls close together on one channel are one conversation. Open a call to see all of it.",
    h("div", {}, h("div", { class: "acts" }, save, alert), actionNote)),
    h("form", { class: "sbox", role: "search", on: { submit } }, h("label", { class: "sr", for: "q" }, "Search the calls"), box, h("button", { class: "btn main" }, "Search")),
    problem,
    !worklist && duringCalls(ctx, initial), speech,
    worklist && h("p", { class: "quiet small" }, "Speech worklist: newest first, without word searches. Search, saving filters and alerts are unavailable for this list. Opening a call shows its full conversation separately."),
    (!each || worklist) && h("p", { class: "quiet small" }, QUALITY_NOTE),
    h("div", { class: "sbar" },
      check("Include short and silent calls", {
        id: "c-include", checked: one(filters, "call_visibility") === "all" || (Boolean(worklist) && !one(filters, "call_visibility")),
        on: { change: ({ target }) => open((now) => ({ ...now, call_visibility: worklist ? (target.checked ? "" : "visible") : (target.checked ? "all" : "") })) },
      }),
      choice("What to list", [["", "Conversations"], ["calls", "Calls"]], each ? "calls" : "", (tab) => open((now) => now, tab)),
      order, groupControl, density, liveFollow, all,
      h("span", { class: "quiet small" }, each ? "Every call on its own." : "One card for each conversation with a call that fits.")),
    h("div", { class: "split" },
      side,
      resultsSection));
  completeQuery(box, ctx.signal);

  views.set(view, {
    leave() {
      box.blur(); // Close suggestions before the router detaches this cached view.
      asking?.abort();
      for (const one_ of people) one_.leave();
      list.pause();
    },
    /** Everything goes on where it was, so the page is the same as for someone who never left. */
    resume() {
      if (state === "gone") {
        // Another page was opened from here. This is the one before it, in its boxes too.
        state = "here";
        next = filters;
        nextTab = ctx.address.tab;
        nextSort = sort;
        if (order) order.querySelector("select").value = sort || "newest";
        box.value = typed;
        redraw(controls);
        redraw(drawSpeech);
      }
      resultsSection.classList.toggle("compact", Boolean(settings.compact));
      density.querySelector("input").checked = Boolean(settings.compact);
      liveFollow.querySelector("input").checked = Boolean(settings.liveFollow);
      grouped.set(grouping());
      for (const one_ of people) one_.resume();
      list.resume();
      if (state === "asking") ask();
    },
  });
  if (worklist) box.form.querySelector("button").disabled = true;
}

export default {
  title: "Calls and conversations",
  styles: true,
  render,
  leave: (view) => views.get(view)?.leave(),
  resume: (view) => views.get(view)?.resume(),
};
