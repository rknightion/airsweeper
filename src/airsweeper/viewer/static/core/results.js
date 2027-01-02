// The result list that every screen with items shares, and the names of its filters in an address.
//
//   const list = resultList(ctx, { fixed: { kind: "message" } });
//   view.append(list.node);
//
// The rows, the counts, the actions and the link "Open in Search" all come from one set of filters,
// those of the address together with "fixed". So none of them can lose a filter that another has.
//
// Filters in an address have the names of the search box, and "q" holds what was typed:
//   kind type check receiver recording decoder frame modulation signal_group role tag has
//   id          EX-101, or dmr-radio::EX-101 for one system
//   freq        153025000, 153025000~5000 or 153000000..154000000, in hertz
//   snr level width length     30.. or ..60 or 30..60, in dB, dBFS, hertz and seconds
//   from to     a moment with its zone      encrypted routine    yes or no
//   text said note name place correction    a word in that place
//   field.NAME  a decoder's own field, such as field.opcode=4
//   bbox near   comma-separated geographic bounds and radius, as in the search box
//   exclude_NAME    exclude an address filter, such as exclude_type or exclude_id
//   filter      structured API conditions, including what the ordinary controls cannot edit
//   message_group    messages, pages (address only), batches or reports
//   checked_clear    require a passed check and a clear item
// A name that is not here is an error on the page, because leaving it out would show too much.
//
// A row opens its item through core/rows.js, as {key, rec}. The detail panel follows the address.
import { actionButtons } from "./actions.js";
import { burstFacts, collapseBursts } from "./bursts.js";
import { change, link } from "./address.js";
import { ApiError, get, send } from "./api.js";
import { edit } from "./dialog.js";
import { h, styles } from "./dom.js";
import { editEvents } from "./editing.js";
import { nextChange, version } from "./events.js";
import { redraw } from "./focus.js";
import { count, hz, mhz, seconds } from "./format.js";
import { roleName, schemeName, statusName } from "./names.js";
import { icon } from "./icons.js";
import { anchor, badge, button, check, CHECKS, chip, field, note, partyChip, PROTECTION_LABELS, protectionBadge } from "./parts.js";
import { itemList, itemRow, table, tableRow } from "./rows.js";
import { message } from "./states.js";
import { SELECT_RESULT_KEY, singleKeysEnabled } from "./shortcuts.js";
import { possible } from "./suggestions.js";
import { date, dateOf, day, full, time, zone } from "./time.js";
import { playButton } from "../panel/conversation.js";

const PAGE = 50;
const LOOK_AGAIN = 30_000; // for new arrivals

const LISTS = {
  kind: "kinds", type: "types", check: "checks", receiver: "receivers", recording: "recordings",
  decoder: "decoders", frame: "frame_types", modulation: "modulations", signal_group: "signal_groups",
  role: "roles", tag: "tags", has: "has", protection: "protections",
};
const RANGES = { snr: "snr_db", level: "level_db", width: "width_hz", length: "seconds" };
const SINGLES = ["from", "to", "message_group", "call_visibility"];
const SWITCHES = ["encrypted", "routine", "historical", "checked_clear"];
const FLAGS = { yes: true, true: true, no: false, false: false };
const PLACES = ["text", "said", "note", "name", "place", "correction"];

// Words for the values. The maps have no prototype, because a value may be called "constructor".
export const KINDS = { __proto__: null, call: "Calls", message: "Messages", signal: "Unknown signals", frame: "Routine frames" };
export const STATES = { __proto__: null, passed: "Check passed", failed: "Check failed", none: "No check" };
export const MESSAGE_GROUPS = { __proto__: null, messages: "Messages", pages: "Pages without text", batches: "Batch checks", reports: "Protocol reports" };
export const HAS = { __proto__: null, audio: "Sound", note: "Note", tag: "Tag", favourite: "Favourite", correction: "Correction", position: "Position", transcript: "Transcript" };
const NAMES = {
  __proto__: null, type: "Type", receiver: "Receiver", recording: "Recording", decoder: "Decoder", frame: "Frame type",
  modulation: "Modulation", signal_group: "Group of signals", role: "Role", tag: "Tag", snr: "Strength", level: "Level",
  width: "Width", length: "Length", from: "From", to: "Before", id: "Identity",
};
const ONE = { __proto__: null, call: ["call", "calls"], message: ["message", "messages"], signal: ["signal", "signals"], frame: ["routine frame", "routine frames"] };
const FOUND_IN = { __proto__: null, said: "transcript", name: "name", field: "field" };

export const many = (n, [one, more]) => `${count(n)} ${n === 1 ? one : more}`;
export const kindCount = (n, kind) => many(n, ONE[kind] || [kind, kind]);

const values = (value) => [value].flat().filter((one) => one !== undefined && one !== null && one !== "").map(String);
const refuse = (text) => {
  throw new ApiError({ code: "bad_filter", message: text, retry: false }, 400);
};

function range(name, text) {
  const [, low, , high] = /^(-?\d+(\.\d+)?)?\.\.(-?\d+(\.\d+)?)?$/.exec(text) || [];
  if (low || high) return { ...(low && { low: Number(low) }), ...(high && { high: Number(high) }) };
  if (/^-?\d+(\.\d+)?$/.test(text)) return { low: Number(text), upto: Number(text) };
  return refuse(`The filter ${name} in this address cannot be read: ${text}`);
}

function frequency(text) {
  const exact = /^(\d+)(?:~(\d+))?$/.exec(text);
  return exact ? { hz: Number(exact[1]), tolerance: Number(exact[2] || 0) } : range("freq", text);
}

const text = (value) => typeof value === "string" && value !== "";
const fullId = (value) => value.split(":").length === 3;
const decimal = (n) => typeof n === "number" && /^-?\d+(\.\d+)?$/.test(String(n));

function rangeAddress(part, exact) {
  if (!part || typeof part !== "object") return;
  const { low, high, upto } = part;
  const keys = Object.keys(part);
  if (exact && keys.length === 2 && low === upto && decimal(low)) return String(low);
  if (keys.length && keys.every((key) => ["low", "high"].includes(key) && decimal(part[key]))) return `${low ?? ""}..${high ?? ""}`;
}

function frequencyAddress(part) {
  const { hz: centre, tolerance = 0 } = part;
  if (centre === undefined) return rangeAddress(part, false);
  if ([centre, tolerance].every((n) => Number.isSafeInteger(n) && n >= 0) && Object.keys(part).every((key) => ["hz", "tolerance"].includes(key))) {
    return `${centre}~${tolerance}`;
  }
}

// URL parameters are grouped by name when read. Leave the whole list packed if that would
// reorder it, or if even one part cannot be represented without changing its meaning.
function namedParts(parts, read) {
  if (!Array.isArray(parts) || !parts.length) return;
  const made = Object.create(null);
  let previous;
  for (const part of parts) {
    const pair = part && typeof part === "object" && read(part);
    if (!pair) return;
    const [name, value] = pair;
    if (name !== previous && Object.hasOwn(made, name)) return;
    (made[name] ??= []).push(value);
    previous = name;
  }
  return made;
}

/** Expose editable top-level parts of a stored scope and keep the rest as structured JSON. */
export function addressFilters(filter) {
  const packed = { ...filter };
  const filters = Object.create(null);
  const take = (key, read) => {
    if (!Object.hasOwn(packed, key)) return;
    const named = read(packed[key]);
    if (!named) return;
    Object.assign(filters, named);
    delete packed[key];
  };
  for (const [name, key] of Object.entries(LISTS)) take(key, (list) => Array.isArray(list) && list.length && list.every(text) && { [name]: list });
  for (const name of [...SINGLES, "mode"]) take(name, (value) => text(value) && { [name]: value });
  for (const name of SWITCHES) take(name, (value) => typeof value === "boolean" && { [name]: value ? "yes" : "no" });
  for (const [name, key] of Object.entries(RANGES)) take(key, (part) => {
    const value = rangeAddress(part, true);
    return value && { [name]: value };
  });
  take("frequencies", (list) => namedParts(list, (part) => {
    const value = frequencyAddress(part);
    return value && ["freq", value];
  }));
  take("identities", (list) => namedParts(list, (part) => {
    const value = part.id || part.value;
    return text(value) && Object.keys(part).length === 1 && Object.hasOwn(part, fullId(value) ? "id" : "value") && ["id", value];
  }));
  take("words", (list) => namedParts(list, (part) =>
    Object.keys(part).length === 2 && PLACES.includes(part.place) && text(part.text) && [part.place, part.text]));
  take("fields", (list) => namedParts(list, (part) =>
    Object.keys(part).length === 2 && text(part.name) && text(part.value) && [`field.${part.name}`, part.value]));
  if (Object.keys(packed).length) filters.filter = JSON.stringify(packed);
  return filters;
}

function area(name, value) {
  const parts = value.split(",").map((part) => part.trim());
  const size = name === "bbox" ? 4 : 3;
  if (parts.length !== size || parts.some((part) => !/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(part) || !Number.isFinite(Number(part)))) {
    refuse(`The filter ${name} needs ${size} comma-separated numbers.`);
  }
  return parts.map(Number);
}

function structuredFilter(text) {
  let parsed;
  try {
    parsed = JSON.parse(text, (_, value) => {
      if (typeof value === "number" && !Number.isFinite(value)) throw new RangeError();
      return value;
    });
  } catch {
    refuse("The filter in this address is not valid JSON.");
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) refuse("The filter in this address must be a JSON object.");
  return parsed;
}

/** What the search service is asked for. GET encodes the filter as text; Alerts can post the object. */
export function question(filters, { structured = false } = {}) {
  const made = Object.create(null);
  const add = (name, value) => (made[name] ??= []).push(value);
  const once = (name, key, value) => {
    if (Object.hasOwn(made, key)) refuse(`The filter ${name} is given twice.`);
    made[key] = value;
  };
  // This Calls control is a numeric field comparison, not a level_db range.
  if (Object.hasOwn(filters, "audio_peak_min")) {
    const { audio_peak_min, ...other } = filters;
    const peaks = values(audio_peak_min);
    if (peaks.length) {
      const [min] = peaks;
      const value = Number(min);
      if (peaks.length !== 1 || !/^-?(?:\d+(?:\.\d+)?|\.\d+)$/.test(min) || value < -100 || value > 0) {
        refuse("The minimum audio peak is one number from -100 to 0 dBFS.");
      }
      add("fields", { name: "audio_peak_dbfs", op: ">=", value });
    }
    filters = other;
  }
  for (const [name, given] of Object.entries(filters)) {
    const prefix = name.startsWith("exclude_") ? "exclude_" : "";
    const key = name.slice(prefix.length);
    for (const value of ["q", "mode", "hybrid", "filter"].includes(name) ? [] : values(given)) {
      if (Object.hasOwn(LISTS, key) && !(prefix && key === "role")) add(prefix + LISTS[key], value);
      else if (PLACES.includes(key)) add(`${prefix}words`, { text: value, place: key });
      else if (key === "id") add(`${prefix}identities`, fullId(value) ? { id: value } : { value });
      else if (key.startsWith("field.")) add(`${prefix}fields`, { name: key.slice(6), value });
      else if (Object.hasOwn(RANGES, name)) once(name, RANGES[name], range(name, value));
      else if (name === "freq") add("frequencies", frequency(value));
      else if (SINGLES.includes(name)) once(name, name, value);
      else if (["bbox", "near"].includes(name)) once(name, name, area(name, value));
      else if (SWITCHES.includes(name) || name === "exclude_encrypted") {
        once(name, name, Object.hasOwn(FLAGS, value) ? FLAGS[value] : refuse(`The filter ${name} is yes or no.`));
      } else refuse(`Search has no filter called ${name}.`);
    }
  }
  const packed = values(filters.filter);
  if (packed.length > 1) refuse("The structured filter is given twice.");
  // Do not let ordinary address filters silently overwrite parts of a stored scope.
  if (packed.length) for (const [key, value] of Object.entries(structuredFilter(packed[0]))) once(key, key, value);
  const [mode = made.mode ?? "exact"] = values(filters.mode);
  if (Object.hasOwn(made, "mode") && made.mode !== mode) refuse("The address gives two different search modes.");
  return { q: values(filters.q).join(" ").trim(), filter: structured ? made : JSON.stringify(made), mode, zone: zone() };
}

/**
 * What a list holds. path: the service with the pages, "/count" and "/arrivals". one: the words for
 * one and for several. row(row, extra): the element. fresh: what the notice of new ones says.
 * title(row): its name for a screen reader. picks(row): the items that an action gets for it.
 * freeze: where an action writes down every match, with question() and the marker of the target.
 */
const ITEMS = {
  path: "/search", one: ["item", "items"], fresh: ["new item", "new items"], freeze: "/search/freeze",
  row: (row, extra) => asRow(row, extra), title: (row) => title(row), picks: (row) => [{ key: row.key, rec: row.recording }],
};

export const firstPage = (filters, signal, { path, sort, ask = question } = ITEMS) =>
  get(path, { ...ask(filters), sort, limit: PAGE }, signal);

/** Freeze the displayed query, not a Search approximation of a specialised worklist. */
export const freezeMatches = (target) => target.freezeMatches ? target.freezeMatches() :
  send("POST", target.freeze || "/search/freeze", { ...question(target.address.filters), marker: target.marker });

export const callWorkRows = (path) => ({ ...ITEMS, path, freeze: `${path}/freeze`, one: ONE.call });

const titles = new Map(); // the plain names of types, as the service gave them
const typeName = (type) => titles.get(type) || type;

const near = (tolerance) => (tolerance ? `, ${hz(tolerance)} on both sides` : ", exactly");

export function identityParts(id) {
  try {
    const parts = id.split(":").map(decodeURIComponent);
    if (parts.length === 3 && parts[0] && parts[2]) return { scheme: parts[0], network: parts[1], value: parts[2] };
  } catch {
    // An unreadable address is reported by the screen or the search service.
  }
}

export function identityLabel(id) {
  const who = identityParts(id);
  return who ? `${schemeName(who.scheme)} ${who.value}${who.network ? ` on ${who.network}` : ""}` : id;
}

/** A filter of an address in words, for its chip. */
export function describe(name, value) {
  if (name === "filter") return "Saved search conditions";
  if (name.startsWith("exclude_")) return `Exclude: ${describe(name.slice(8), value)}`;
  if (name === "id") return identityLabel(value);
  if (name === "field.status" && !/^\d+$/.test(value)) return statusName(value);
  if (name === "field.ctcss_hz") return `CTCSS tone: ${value} Hz`;
  if (name === "field.dcs_code") return `DCS code: ${value}`;
  if (name === "field.ran") return `RAN: ${value}`;
  if (name === "field.nac") return `NAC: ${value}`;
  if (name === "field.network") return `Network: ${value}`;
  if (name === "audio_peak_min") return `Audio peak: at least ${value} dBFS`;
  if (name === "field.privacy_evidence") return `DMR privacy evidence: ${value}`;
  if (name === "kind") return KINDS[value] || value;
  if (name === "message_group") return MESSAGE_GROUPS[value] || value;
  if (name === "check") return STATES[value] || value;
  if (name === "checked_clear") return FLAGS[value] ? "Checked and clear" : "Any check and privacy state";
  if (name === "type") return `Type: ${typeName(value)}`;
  if (name === "role") return `Role: ${roleName(value)}`;
  if (name === "has") return `Has: ${HAS[value] || value}`;
  if (name === "mode") return value === "fuzzy" ? "Fuzzy" : value;
  if (name === "encrypted") return FLAGS[value] ? "Encrypted" : "Not encrypted";
  if (name === "protection") return `Protection: ${PROTECTION_LABELS[value] || value}`;
  if (name === "call_visibility") return value === "visible" ? "Without short and silent calls" : value === "hidden" ? "Hidden calls" : "All calls";
  if (name === "historical") return FLAGS[value] ? "Historical calls only" : "Any history";
  if (name === "routine") return FLAGS[value] ? "With routine frames" : "Without routine frames";
  if (name === "from" || name === "to") return `${NAMES[name]} ${Number.isNaN(Date.parse(value)) ? value : full(value)}`;
  const [low, high] = value.split("..");
  const edges = (show) => (high === undefined ? show(low) : [low && `from ${show(low)}`, high && `below ${show(high)}`].filter(Boolean).join(" "));
  if (name === "freq") {
    const [centre, tolerance] = value.split("~");
    return `Frequency ${high === undefined ? mhz(centre) + near(Number(tolerance || 0)) : edges(mhz)}`;
  }
  const units = { __proto__: null, snr: (v) => `${v} dB`, level: (v) => `${v} dBFS`, width: (v) => hz(Number(v)), length: (v) => seconds(Number(v)) };
  if (units[name]) return `${NAMES[name]} ${edges(units[name])}`;
  return `${NAMES[name] || name.replace(/^field\./, "")}: ${value}`;
}

/** Take a part out of what was typed, or put another in its place. The server counts whole characters. */
export function retype(q, [start, end], text = "") {
  const all = Array.from(q);
  return [all.slice(0, start).join("").trimEnd(), text, all.slice(end).join("").trimStart()].filter(Boolean).join(" ");
}

function hertz(text, unit, what) {
  const value = Number(text.trim().replace(",", ".")) * unit;
  if (!text.trim() || !Number.isFinite(value) || value < 0) throw new Error(`Write the ${what} as a number.`);
  if (Math.abs(value - Math.round(value)) > 1e-3) throw new Error(`The ${what} has no parts smaller than 1 Hz.`);
  return Math.round(value);
}

/** Megahertz, as typed, in whole hertz. */
export const megahertz = (text) => hertz(text, 1e6, "frequency");

function editFrequency(now, save) {
  edit({
    title: "Change the frequency",
    body: [
      field("Frequency in MHz", { name: "mhz", value: mhz(now.hz).replace(" MHz", ""), inputmode: "decimal" }),
      field("Tolerance on both sides in kHz", { name: "khz", value: now.tolerance / 1e3, inputmode: "decimal", hint: "0 finds exactly this frequency." }),
    ],
    save: "Search",
    onSave: ({ mhz: centre, khz }) => save(megahertz(centre), hertz(khz || "0", 1e3, "tolerance")),
  });
}

const person = ({ name, value }) => (name ? `${name} (${value})` : value);

function title(row) {
  if (row.unconfirmed) return "Unconfirmed sensor report";
  if (row.text) return row.text;
  const from = row.identities.filter((one) => ["sender", "source", "device"].includes(one.role));
  const to = row.identities.filter((one) => !from.includes(one));
  const [a, b] = [from, to].map((list) => [...new Set(list.map(person))].slice(0, 3).join(", "));
  if (a || b) return a && b ? `${a} to ${b}` : a || b;
  if (row.kind === "call") return [row.title || "Call", time(row.t), row.freq_hz != null && mhz(row.freq_hz)].filter(Boolean).join(", ");
  return row.kind === "signal" ? "Unknown signal" : "No text";
}

/** Why a row fits: each part of the search with the places where it was found. */
export function reasons(row) {
  return row.matched.filter((one) => one.in.length).map((one) => {
    const roles = (one.identities || []).map(({ id, role }) => {
      const scheme = identityParts(id).scheme;
      return role === "group" ? schemeName(scheme) : `${roleName(role, scheme)} on ${schemeName(scheme)}`;
    });
    const places = one.in.filter((place) => place !== "identity").map((place) => FOUND_IN[place] || place);
    const asked = one.identities ? identityParts(one.asked)?.value || one.asked : one.asked;
    const label = asked.startsWith("status:") && (row.kind === "call" || row.members) ? statusName(asked.slice(7)) : asked;
    return h("span", { class: "why" }, `Found ${label}: ${[...new Set([...roles, ...places])].join(", ")}`);
  });
}

const PICTURES = { __proto__: null, call: "call", message: "msg", frame: "packet", signal: "q" };
const FROM_ROLES = new Set(["sender", "source", "device"]);
const TO_ROLES = new Set(["group", "receiver", "destination"]);

/** Speaker -> talkgroup chips for a transcribed call row, kept beside the transcript snippet. */
function callParties(row) {
  const speaker = row.identities.find((one) => FROM_ROLES.has(one.role));
  const talkgroup = row.identities.find((one) => TO_ROLES.has(one.role));
  if (!speaker && !talkgroup) return null;
  return h("span", { class: "call-parties" },
    speaker && partyChip(speaker, { role: speaker.role, plain: true }),
    speaker && talkgroup && h("span", { class: "arrow", "aria-hidden": "true" }, " → "),
    talkgroup && partyChip(talkgroup, { role: talkgroup.role, plain: true }));
}

/** One item of the search service as a row of the page. */
export function asRow(row, extra) {
  return itemRow({
    item: { key: row.key, rec: row.recording },
    icon: row.encrypted ? "lock" : PICTURES[row.kind] || "q",
    dashed: row.kind === "signal",
    title: title(row),
    sub: [
      row.title !== title(row) && row.title, // an unknown signal has said it already
      row.kind === "call" && row.text && callParties(row),
      row.freq_hz !== null && h("span", { class: "freq" }, mhz(row.freq_hz)),
      row.channel_name && h("span", { class: "channel-name" }, row.channel_name),
      row.suggestion && h("span", { class: "tag suggestion" }, possible(row.suggestion.label)),
      row.seconds !== null && seconds(row.seconds),
      protectionBadge(row.protection || (row.encrypted ? "encrypted" : "clear"), {
        headerOnly: row.header_only, keySource: row.key_source,
      }),
      (row.checked === "failed" || (row.checked === "none" && !row.unconfirmed && row.kind !== "call" && row.kind !== "signal")) && CHECKS[row.checked](),
      ...row.tags.map((tag) => chip(tag)),
      ...reasons(row),
    ].filter(Boolean),
    time: time(row.t),
    day: date(row.t),
    strength: row.snr_db ?? undefined,
    after: row.kind === "call" && !row.encrypted && playButton({ key: row.key, rec: row.recording }, title(row).slice(0, 60)),
    ...extra,
  });
}

/** Use only observations the service chose to show. A card carries one matching call's facts. */
function callBadges({ call_metadata, members }) {
  if (!call_metadata) return;
  const { ctcss_hz, dcs_code, audio_peak_dbfs, privacy_evidence } = call_metadata;
  const labels = [Number.isFinite(ctcss_hz) && `CTCSS ${ctcss_hz} Hz`,
    typeof dcs_code === "string" && dcs_code && `DCS ${dcs_code}`,
    Number.isFinite(audio_peak_dbfs) && `Audio peak ${audio_peak_dbfs} dBFS`,
    typeof privacy_evidence === "string" && privacy_evidence && `DMR privacy evidence: ${privacy_evidence}`,
  ].filter(Boolean);
  if (labels.length) return h("span", { class: "call-evidence-badges" },
    members && h("span", {}, "Matching call evidence:"), labels.map((label) => badge(label)));
}

const COUNTS = (one, items = (n) => many(n, one)) => ({
  __proto__: null,
  pending: () => [icon("clock"), "Counting"],
  working: (n) => [icon("clock"), `${count(n)} so far, still counting`],
  "at least": (n) => `${count(n)}+ ${one[1]}`,
  stale: (n) => [items(n), badge("More may appear", { icon: "clock" })],
  exact: items,
  failed: () => "Not counted",
});

/**
 * fixed: filters that the screen itself sets, such as {kind: "message"}.
 * endpoint: a Search-compatible address for rows; counts and arrivals still use Search.
 * grid: {label, columns} for a table instead of the two-line result list.
 * first: a promise of the first page, if it was already asked for with firstPage().
 * open(update): what to do when the filters change here. update(filters) returns the new ones, so
 *   that two quick changes add up. Without it the address changes.
 * refused(error): told when the search itself is wrong, to say so beside the box.
 * answered(reply, signal): told about the first page, once its rows are drawn, and again each time
 *   the list goes on after pause(), because that stopped the signal and all that was asked with it.
 * of: what the list holds, such as conversations. Without it, items.
 * decorate(element, items): add an indicator to a new row. pauseArrivals(): defer polling.
 * followArrivals(): when true, new arrivals refresh the list and keep filters, selection and place.
 * sort: the order to pass to this list's page endpoint, if it offers a choice.
 * scope: a worklist that owns its request, response check, freeze body and matching playback.
 * It can supply an expiry action when reloading the same address cannot recover.
 *
 * Call pause() from the screen's leave() and resume() from its resume(). A list that was thrown away
 * stops on its own.
 */
export function resultList(ctx, { fixed = {}, first, open, refused, answered, of = ITEMS, endpoint = of.path, grid, decorate, pauseArrivals,
  followArrivals, sort = ctx.address.screen === "search" ? ctx.address.sort : undefined, scope, collapse } = {}) {
  styles("screens/search.css");
  const ask = scope?.ask || question;
  const counts = COUNTS(of.one);
  const callList = ctx.address.screen === "calls";
  const address = change(ctx.address, { item: undefined, filters: fixed });
  const { filters } = address;
  // Conversation order applies to cards, not to the individual items shown in Search.
  const toSearch = () => link("search", { filters, sort: callList ? undefined : address.sort });
  const show = open || ((update) => ctx.go(link(ctx.address.screen, { ...ctx.address, item: undefined, filters: update(ctx.address.filters) }), { replace: true }));

  const chips = h("div", { class: "active", role: "group", "aria-label": "Filters in use" });
  const notes = h("div");
  const total = h("b", { class: "count", role: "status" });
  const hidden = h("span", { class: "hidden-count" });
  const historical = callList && !scope && h("span", { class: "historical-count quiet small", role: "status" });
  const news = h("span", { class: "news", role: "status" });
  const all = check("", { on: { change: (event) => pickAll(event.target.checked) }, "data-name": "select all" });
  const acts = h("div", { class: "with", role: "group", "aria-label": "Do something with the items", hidden: true });
  const bar = h("div", { class: "rbar" },
    h("div", { class: "rline" }, total, hidden, historical,
      !scope && ctx.address.screen !== "search" && anchor("Open in Search", toSearch(), { cls: "btn small" })),
    h("div", { class: "rline" }, all, news), acts);
  const columns = grid && [...grid.columns, { label: "Select", cell: pickBox }];
  const list = grid ? table({ label: grid.label, columns, rows: [] }) : itemList([]);
  const rows = grid ? list.querySelector("tbody") : list;
  const foot = h("div", { class: "foot" });
  const node = h("div", { class: "results" }, chips, notes, of.header, bar, list, foot);
  // Counts, notices and actions can wrap independently of the viewport width.
  const size = new ResizeObserver(() => node.style.setProperty("--rbar-height", `${bar.offsetHeight}px`));
  size.observe(bar, { box: "border-box" });
  ctx.signal.addEventListener("abort", () => size.disconnect(), { once: true });

  const picks = new Map();
  const playable = new WeakSet();
  let restoring = ctx.place;
  let lost = false;
  let run; // the present search: how far it is, and what it said
  let live; // what is going on for it now; stopped by pause()
  let needsRefresh = false; // an edit can change which items match even while this list is paused

  const begin = () => ({
    after: undefined, shown: 0, rows: [], want: restoring?.depth || PAGE, held: false, back: null, behind: false, loading: false, empty: null, reply: null, trouble: null,
    historical: { state: "pending" }, omitted: { state: "pending" }, count: { state: "pending" }, routine: { state: "pending" }, news: "", due: Date.now() + LOOK_AGAIN, arrivals: version("arrival"),
  });

  // ---- The filters in use

  const pill = (label, remove, change_) => {
    const aria = `Remove the filter ${label}`;
    if (!change_) return button(label, remove, { cls: "small pill", icon: "x", aria });
    return h("span", { class: "btn small pill two-part" }, button(label, change_, { cls: "link", name: "change the frequency", tip: "Change it" }),
      button("", remove, { cls: "tiny", icon: "x", aria }));
  };

  function drawChips() {
    const own = ctx.address.filters;
    const q = values(own.q).join(" ").trim();
    const parts = new Map(); // one part of the text can say several things, such as on:2025-10-26
    for (const one of run.reply?.read || []) {
      const key = one.at.join();
      parts.set(key, { at: one.at, says: [...(parts.get(key)?.says || []), one] });
    }
    const typed = [...parts.values()].map(({ at, says }) => {
      const frequencies = says.flatMap((one) => one.filter.frequencies || []);
      const exact = says.length === 1 && frequencies.length === 1 && frequencies[0].hz !== undefined && frequencies[0];
      const label = exact ? describe("freq", `${exact.hz}~${exact.tolerance}`) : says.map((one) => (one.filter.types ? one.filter.types.map((type) => describe("type", type)).join(", ") : one.says)).join(", ");
      const write = (centre, tolerance) => show((now) => ({ ...now, q: retype(q, at, `freq:${mhz(centre).replace(" MHz", "")}${tolerance ? `~${tolerance / 1e3}kHz` : ""}`) }));
      return pill(label, () => show((now) => ({ ...now, q: retype(q, at) })), exact && (() => editFrequency(exact, write)));
    });
    const set = Object.entries(own).filter(([name]) => name !== "q" && name !== "hybrid" && !Object.hasOwn(fixed, name)).flatMap(([name, list]) =>
      list.map((value) => {
        const others = (now) => (now[name] || []).filter((one) => one !== value);
        const exact = name === "freq" && /^\d+(~\d+)?$/.test(value) && frequency(value);
        const write = (centre, tolerance) => show((now) => ({ ...now, freq: [...others(now), `${centre}~${tolerance}`] }));
        const label = name === "speech" && scope ? scope.label(value) : describe(name, value);
        return pill(label, () => show((now) => ({ ...now, [name]: others(now) })), exact && (() => editFrequency(exact, write)));
      }));
    const each = [...typed, ...set];
    redraw(() => chips.replaceChildren(...each, ...(each.length ? [button("Clear all", () => show(() => ({})), { cls: "link" })] : [])));
    chips.hidden = !each.length;
  }

  // ---- Counts, choices and actions

  // Save only addresses of items, never their contents or the server's temporary cursors.
  // For a conversation, check the members too before offering an action on the whole card.
  const keys = (items) => items.map(({ key, rec }) => `${key} ${rec}`).join(",");
  const boxes = () => [...rows.querySelectorAll(".pick input")];
  function place(focus = document.activeElement) {
    if (restoring) return restoring;
    const row = focus.closest("[data-key]") || rows.querySelector(".open");
    const anchor = row && rows.contains(row) && row.querySelector(".pick input")?.value;
    return { depth: run.shown, selected: [...picks].map(([id, items]) => [id, keys(items)]), lost,
      anchor, offset: anchor && row.getBoundingClientRect().top, y: scrollY };
  }

  let pending;
  function remember() {
    clearTimeout(pending);
    if (node.isConnected) ctx.remember?.(place());
  }
  if (ctx.remember) {
    // Tabbing down the rows can finish a scroll on every key. WebKit shares a
    // quota between these snapshots and navigation. Save once the list settles,
    // or measure immediately on departure, even before the last scrollend.
    // A menu link may already have taken focus. Use the last focus inside the view.
    ctx.onDeparture((focus) => {
      clearTimeout(pending);
      if (node.isConnected && run.shown) return place(focus?.isConnected ? focus : undefined);
    });
    addEventListener("scrollend", () => {
      if (!node.isConnected) return;
      clearTimeout(pending);
      pending = setTimeout(remember, 300);
    }, { signal: ctx.signal });
    // The detail panel changes the list width. Measure after its opener has run.
    rows.addEventListener("click", (event) => {
      if (event.target.closest("[data-open]")) remember();
    });
    addEventListener("pagehide", remember, { signal: ctx.signal });
  }

  function recover() {
    const saved = restoring;
    restoring = undefined;
    const byId = new Map(boxes().map((box) => [box.value, box]));
    lost = saved.lost || saved.selected.some(([id, members]) => {
      const box = byId.get(id);
      return !box || keys(box.items) !== members;
    });
    if (!lost) for (const [id] of saved.selected) {
      const box = byId.get(id);
      box.checked = true;
      picks.set(id, box.items);
    }
    for (const box of byId.values()) box.disabled = false;
    drawPicks();
    const row = byId.get(saved.anchor)?.closest("[data-key]");
    // Back after a reload focuses the heading while the rows are still loading.
    if (row && !ctx.address.item && document.activeElement.matches("body, #view h1")) {
      row.querySelector("[data-open]").focus({ preventScroll: true });
    }
    scrollTo(0, row ? scrollY + row.getBoundingClientRect().top - saved.offset : saved.y);
    remember();
  }

  function drawCounts() {
    const { state, count: n } = run.count;
    // The list and its counter advance independently through the same search.
    const progress = state === "working" ? Math.max(n, run.shown) : n;
    // Counting again cannot help a list from before a restart of the viewer. Its foot offers to load it again.
    const again = (name, aria) => run[name].state === "failed" && run.trouble?.code !== "list_expired" &&
      button("Count again", () => { run[name] = { state: "pending" }; tally(); }, { cls: "link", name: `count again: ${name}`, aria });
    redraw(() => total.replaceChildren(...[counts[state](progress), again("count")].flat().filter(Boolean)));
    total.dataset.state = run.reply?.preview ? "preview" : state;
    if (scope) { drawPicks(); return; }
    const left = callList ? run.omitted : run.routine;
    const words = left.count > 0 && left.state in counts && left.state !== "failed" && left.state !== "pending";
    const more = left.state === "at least" ? "+" : "";
    if (callList) {
      const label = left.state === "pending" ? "Counting hidden calls…"
        : `${count(left.count)}${more}${left.state === "working" ? " so far" : ""} ${left.count === 1 ? "call" : "calls"} hidden`;
      redraw(() => hidden.replaceChildren(...(left.state === "failed"
        ? ["Hidden calls not counted", again("omitted", "Count hidden calls again")].filter(Boolean) : [label])));
      const old = run.historical;
      const suffix = { working: " so far", "at least": "+", stale: " (out of date)" }[old.state] || "";
      const history = old.state === "pending" ? "Counting historical calls…"
        : `${count(old.count)}${suffix} historical ${old.count === 1 ? "call" : "calls"}${old.count ? ": grouping not available" : ""}`;
      redraw(() => historical.replaceChildren(...(old.state === "failed"
        ? ["Historical calls not counted", again("historical", "Count historical calls again")].filter(Boolean) : [history])));
      historical.dataset.state = old.state;
    } else redraw(() => hidden.replaceChildren(...(words
      ? [`${count(left.count)}${more} routine ${left.count === 1 ? "frame" : "frames"} hidden`, button("Show them", () => show((now) => ({ ...now, routine: "yes" })), { cls: "link", name: "show routine frames" })]
      : left.state === "failed" ? ["Routine frames not counted", again("routine", "Count again the routine frames")].filter(Boolean) : [])));
    hidden.dataset.state = left.state;
    drawPicks();
  }

  /** What an action gets. The marker lets it freeze the very list that is on the page. */
  function target() {
    if (picks.size) {
      // Different readings can include the same hearing. Act on it only once.
      const unique = new Map();
      for (const group of picks.values()) {
        for (const item of group) unique.set(`${item.key} ${item.rec}`, item);
      }
      return { items: [...unique.values()], count: unique.size, address };
    }
    // Only a list of items knows how many items all its matches are.
    const known = (of === ITEMS || scope?.view === "rows") && run.count.state === "exact";
    const marker = run.reply?.marker;
    const listed = run;
    const freezeMatches = scope && marker && (async () => {
      try { return await send("POST", of.freeze, scope.freeze(filters, marker)); }
      catch (error) {
        if (run === listed && !ctx.signal.aborted) abandon(error);
        throw error;
      }
    });
    return { items: null, count: known ? run.count.count : null, address, marker, freeze: of.freeze, freezeMatches };
  }

  function drawPicks() {
    const box = all.querySelector("input");
    box.disabled = Boolean(restoring);
    box.checked = picks.size > 0 && picks.size === run.shown;
    box.indeterminate = picks.size > 0 && picks.size < run.shown;
    all.querySelector("span").textContent = picks.size ? `${count(picks.size)} selected${of.picked ? of.picked(target().count) : ""}` : `Select all ${count(run.shown)} shown`;
    all.hidden = !run.shown;
    if (restoring || lost) {
      acts.hidden = false;
      acts.replaceChildren(restoring ? "Restoring your place…" : h("span", { role: "alert" },
        "Your selection changed or is no longer here. Select items again or ",
        button("Use all matches", () => pickAll(false), { cls: "small" })));
      return;
    }
    const given = target();
    const targets = {};
    if (given.items) {
      const items = given.items.filter((item) => playable.has(item));
      targets.queue = items.length ? { ...given, items, count: items.length } : null;
      if (scope) targets.listening = items.length ? { ...targets.queue, playable: true } : null;
    }
    if (scope) {
      // None of these targets can express a speech selector with its current marker.
      Object.assign(targets, { map: null, rule: null, follow: null, alert: null });
      if (!given.items) targets.listening = null;
    }
    // Relevance-ranked groups are not the ordinary search freeze target.
    const buttons = run.shown && (!of.page || given.items) ? actionButtons(given, { targets }) : [];
    const words = given.items ? "With the selected items" : given.count === null ? "With every match, however many" : `With all ${many(given.count, of.one)}`;
    redraw(() => acts.replaceChildren(h("span", { class: "quiet small" }, words), ...buttons));
    acts.hidden = !buttons.length;
  }

  let lastPick;
  rows.addEventListener("keydown", (event) => {
    if (event.key !== SELECT_RESULT_KEY || event.repeat || event.ctrlKey || event.altKey || event.metaKey || event.isComposing ||
      !singleKeysEnabled() || !event.target.closest("[data-open], .pick")) return;
    event.preventDefault();
    event.target.closest("[data-key]")?.querySelector(".pick input")?.click();
  });

  function pickAll(on) {
    lastPick = undefined;
    lost = false;
    picks.clear();
    for (const box of boxes()) {
      if (box.checked !== on) box.checked = on;
      if (on) picks.set(box.value, box.items);
    }
    remember();
    drawPicks();
  }

  function pickBox(row) {
    const id = of.selectionId ? of.selectionId(row) : `${row.key} ${row.recording}`;
    const box = h("input", {
      type: "checkbox", value: id, "aria-label": `Select: ${of.title(row).slice(0, 60)}`, "data-name": "select",
      checked: picks.has(id),
      disabled: Boolean(restoring),
      on: { click: (event) => {
        lost = false;
        let range = [box];
        if (event.shiftKey && lastPick && rows.contains(lastPick)) {
          const shown = boxes();
          const start = shown.indexOf(lastPick), end = shown.indexOf(box);
          range = shown.slice(Math.min(start, end), Math.max(start, end) + 1);
        }
        lastPick = box;
        for (const one of range) {
          one.checked = box.checked;
          if (one.checked) picks.set(one.value, one.items);
          else picks.delete(one.value);
        }
        remember();
        drawPicks();
      } },
    });
    box.items = of.picks(row);
    if (picks.has(id)) picks.set(id, box.items);
    box.items.forEach((item, i) => {
      if (row.members ? row.members[i].sound : row.sound) playable.add(item);
    });
    return h("label", { class: "pick" }, box);
  }

  // ---- The rows

  const collapsing = () => Boolean(collapse?.enabled?.() && !scope);
  const burstWindow = collapse?.windowSeconds ?? 5;
  const burstMembers = new WeakMap();
  const burstItemKey = (row) => `${row.key} ${row.recording}`;

  function rowElement(row, writable = run.writable) {
    return grid
      ? tableRow(row, columns, { key: row.key, rec: row.recording })
      : of.row(row, { before: pickBox(row), writable: Boolean(writable), ...(scope && { after: scope.play(row) }) });
  }

  function burstSummary(group) {
    const facts = burstFacts(group);
    return h("span", { class: "burst-summary" },
      badge(`×${facts.count}`),
      facts.span && h("span", { class: "burst-span" }, facts.span),
      facts.bestSnr && h("span", { class: "burst-best" }, `Best SNR ${facts.bestSnr}`),
      h("span", { class: "quiet small" }, `${facts.count} repeats`));
  }

  function expandedBursts() {
    const open = new Set();
    for (const details of rows.querySelectorAll("details.burst")) {
      if (!details.open) continue;
      for (const id of burstMembers.get(details) || []) open.add(id);
    }
    return open;
  }

  function burstDetails(group, children, opened) {
    const members = group.items.map(burstItemKey);
    const summary = h("summary", { "data-name": `burst ${members[0]}` }, burstSummary(group));
    const body = grid
      ? h("table", { class: "wide burst-children", "aria-label": `${grid.label}: repeated` }, h("tbody", {}, children))
      : h("ul", { class: "rows burst-children" }, children);
    const details = h("details", { class: "burst", open: opened }, summary, body);
    details.open = opened;
    burstMembers.set(details, members);
    return details;
  }

  function drawCollapsed() {
    const expanded = expandedBursts();
    const groups = collapseBursts(run.rows, { windowSeconds: burstWindow });
    const made = [];
    for (const group of groups) {
      if (group.items.length === 1) {
        made.push(rowElement(group.items[0]));
        continue;
      }
      const opened = group.items.some((item) => expanded.has(burstItemKey(item)));
      const details = burstDetails(group, group.items.map(rowElement), opened);
      if (grid) {
        made.push(h("tr", { class: "burst-group", "data-burst-group": "true", "data-burst-count": String(group.items.length) },
          h("td", { colspan: columns.length }, details)));
      } else {
        made.push(h("li", { class: "row burst-group" }, details));
      }
    }
    redraw(() => rows.replaceChildren(...made));
  }

  function nothing() {
    const why = run.empty || (run.behind || run.loading ? "indexing" : "no_matches");
    const again = button("Check again", reload, { cls: "main" });
    const clear = button("Clear all filters", () => show(() => ({})));
    if (scope) return message("empty", { title: "No calls matched this speech worklist",
      text: "Try another transcript state or remove a filter.", actions: [again, clear] });
    // Use the last recording allowed by this search. Before 08:00 it belongs
    // to the previous evening, even on a day when the clocks change.
    const last = run.reply.last_recorded;
    let night;
    if (last) {
      const hour = Number(time(last).slice(0, 2));
      if (hour < 8) night = dateOf(day(dateOf(last))[0] - 1);
      else if (hour >= 18 && dateOf(last) < dateOf(Date.now())) night = dateOf(last);
    }
    const back = anchor("Last recorded night", link("home", { filters: { night } }));
    if (run.routine.count > 0) {
      const frames = button("Show the routine frames", () => show((now) => ({ ...now, routine: "yes" })), { cls: "main" });
      return message("empty", { title: "Only routine frames matched", text: "They are left out until you ask for them.", actions: [frames, clear] });
    }
    const fuzzy = run.reply.filter.words && run.reply.filter.mode !== "fuzzy" &&
      button("Allow small spelling differences", () => show((now) => ({ ...now, mode: "fuzzy" })));
    const reading = run.behind || run.loading;
    const caveat = reading ? " Some recordings are still being read." : "";
    if (run.reply.captured === false || why === "no_capture") {
      return message("no-capture", { text: "No known recording covers this time with these filters." + caveat, actions: [back, clear] });
    }
    return message("empty", {
      title: why === "indexing" ? "Nothing found yet" : "Nothing matched",
      text: "Try fewer words, or remove a filter." + caveat,
      actions: [fuzzy, clear, reading && again, back].filter(Boolean),
    });
  }

  const looked = () => (run.back ? `Looked back to ${full(run.back)}.` : "");
  const keepOn = () => { run.held = false; drawFoot(); look(); };

  function footer() {
    if (run.trouble) return trouble(run.trouble);
    if (!run.reply) return message("loading");
    if (run.reply.preview) return h("div");
    if (run.after === null) {
      if (!run.shown) return nothing();
      const more = run.behind || run.loading;
      return h("p", { class: "quiet center" }, more ? "That is everything so far. Some recordings are still being read, so more may appear." : "That is everything.");
    }
    if (run.held) return h("div", { class: "center quiet" }, `Stopped. ${looked()} `, button("Keep looking", keepOn, { name: "look" }));
    if (run.shown < run.want) {
      const stop = button("Stop", () => { run.held = true; drawFoot(); }, { name: "look", cls: "small" });
      return h("div", { class: "center quiet looking" }, run.shown ? "" : "Nothing found yet. ", `${looked()} Still looking. `, stop);
    }
    const next = () => { run.want = run.shown + PAGE; run.asked = true; look(); };
    return h("div", { class: "center" }, button(of.more || "Show more", next, { name: "more" }), h("span", { class: "quiet small" }, ` ${count(run.shown)} shown`));
  }

  function trouble(error) {
    const known = error.retry !== undefined; // an ApiError, whose sentence is meant for the reader
    if (error.code === "list_expired") {
      const action = scope?.expiryAction?.(filters) ?? button("Load the list again", reload, { cls: "main" });
      return message("error", { title: "This list has expired", text: scope ? "The speech worklist changed." : "The viewer was started again meanwhile.", actions: [action] });
    }
    if (error.suggest) {
      const { from, to: end } = error.suggest;
      const use = button("Search the last day with items", () => show((now) => ({ ...now, from, to: end })), { cls: "main" });
      return message("empty", { title: "This search needs a time range", text: error.message, actions: [use] });
    }
    if (error.status === 400) return message("empty", { title: "Nothing was searched", text: error.message });
    const again = () => { run.trouble = null; look(); };
    return message("error", { text: known ? error.message : undefined, actions: known && !error.retry ? [] : [button("Try again", again, { cls: "main" })] });
  }

  const drawFoot = () => redraw(() => foot.replaceChildren(footer()));

  /** Don't leave an old total or an actionable selection above a rejected worklist. */
  function abandon(error) {
    if (!scope || !["list_expired", "speech_too_large", "speech_unavailable"].includes(error.code)) return false;
    pause();
    picks.clear();
    restoring = undefined;
    lost = false;
    run = { ...begin(), trouble: error };
    rows.replaceChildren();
    news.replaceChildren();
    notes.replaceChildren();
    bar.hidden = true;
    total.textContent = "";
    node.removeAttribute("aria-busy");
    drawFoot();
    return true;
  }

  function took(reply) {
    if (!run.reply) {
      run.reply = reply;
      for (const [type, name] of Object.entries(reply.titles)) titles.set(type, name);
      if (reply.filter.call_visibility !== "visible") run.omitted = { state: "exact", count: 0 };
      if (reply.filter.routine || reply.filter.kinds || reply.filter.message_group) run.routine = { state: "exact", count: 0 };
      picks.clear();
      redraw(() => rows.replaceChildren());
      node.removeAttribute("aria-busy");
      bar.hidden = Boolean(reply.preview);
      drawChips();
      notes.replaceChildren(...reply.notes.map((text) => note(text)));
    }
    run.writable = Boolean(reply.writable);
    run.rows ??= [];
    run.rows.push(...reply.items);
    let made;
    if (collapsing()) {
      if (reply.items.length) drawCollapsed();
      made = [];
      if (reply.items.length && run.asked) run.asked = false;
    } else {
      made = reply.items.map((row) => rowElement(row, run.writable));
      if (decorate) made.forEach((element, i) => decorate(element, of.picks(reply.items[i]), reply.items[i]));
      rows.append(...made);
      if (run.asked && made.length) made[0].querySelector("[data-open]").focus({ preventScroll: true });
      if (made.length) run.asked = false;
    }
    Object.assign(run, { shown: run.rows.length, after: reply.after, back: reply.searched_back_to, loading: !scope && reply.loading, empty: run.empty || reply.empty });
    run.behind ||= reply.indexing;
    // At the end the list itself is the count.
    if (run.after === null || of.page) run.count = { state: run.after ? "at least" : run.behind ? "stale" : "exact", count: run.shown };
    drawCounts();
    if (callList && made.length) made.forEach((element, i) => {
      const evidence = callBadges(reply.items[i]);
      if (evidence) element.querySelector(".row-sub")?.append(evidence);
    });
    if (restoring && (run.shown >= run.want || run.after === null)) recover();
    else if ((made.length || (collapsing() && reply.items.length)) && run.shown > PAGE) remember();
  }

  async function look() {
    const mine = live;
    if (!mine || mine.looking) return;
    mine.looking = true;
    const { signal } = mine;
    try {
      while (run.after !== null && run.shown < run.want && !run.held) {
        drawFoot();
        const early = first;
        first = undefined;
        const { reply: known, after } = run;
        const reply = await (of.page ? of.page(early, after, signal) : early || (known
          ? get(endpoint, { ...ask(filters), sort, after, limit: run.want - run.shown }, signal)
          : firstPage(filters, signal, { path: endpoint, sort, ask })));
        if (signal.aborted) return;
        took(scope ? scope.check(reply, known?.marker) : reply);
        if (!known) answered?.(reply, signal);
        if (run.shown) tally();
      }
    } catch (error) {
      if (signal.aborted || abandon(error)) return;
      if (error.retry === undefined) console.error(error);
      run.trouble = error;
      node.removeAttribute("aria-busy");
      if (!run.reply) {
        rows.replaceChildren();
        bar.hidden = true;
        if (error.status === 400) refused?.(error);
      }
    } finally {
      mine.looking = false;
    }
    drawFoot();
    if (run.reply) {
      tally();
      watch();
    }
  }

  /** Counts come after the rows, so that a slow one never holds them up. They are of this very list:
   *  what arrives later is news, and in no number here. */
  function tally() {
    if (of.page) return;
    drawCounts();
    reckon("count");
    if (scope) return;
    reckon(callList ? "omitted" : "routine");
    if (callList) reckon("historical");
  }

  /** Ask for one count until it is there. Each goes on its own, so that one that waits is
   *  always one that was asked for. */
  async function reckon(name) {
    const mine = live;
    const waits = () => ["pending", "working"].includes(run[name].state);
    if (!mine || mine.counting.has(name)) return;
    mine.counting.add(name);
    const extra = name === "routine" ? { routine: 1 } : {};
    const asked = name === "omitted" ? { ...filters, call_visibility: "hidden" }
      : name === "historical" ? { ...filters, historical: "yes" } : filters;
    while (waits()) {
      let found;
      try {
        found = await get(name === "count" ? `${of.path}/count` : "/search/count", { ...ask(asked), ...extra, after: run[name].after, marker: run.reply.marker }, mine.signal);
      } catch (error) {
        if (mine.signal.aborted || abandon(error)) return;
        if (error.retry === undefined) console.error(error);
        found = { state: "failed" };
        if (waits() && error.code === "list_expired") {
          run.trouble = error;
          drawFoot();
        }
      }
      if (mine.signal.aborted) return;
      // The number is a total already. The list may have ended meanwhile, and then it knows better.
      if (waits()) run[name] = found;
      drawCounts();
      if (name === "routine" && !run.shown && run.after === null) drawFoot(); // they may be all there is
    }
    mine.counting.delete(name);
  }

  /** New arrivals are only announced. The rows stay where they are until the reader asks. */
  async function watch() {
    if (of.page) return;
    const mine = live;
    if (!mine || mine.watching) return;
    mine.watching = true;
    while (!mine.signal.aborted) {
      if (run.arrivals === version("arrival")) await nextChange("arrival", mine.signal, run.due - Date.now());
      if (mine.signal.aborted) return;
      run.arrivals = version("arrival");
      if (document.hidden || pauseArrivals?.()) {
        run.due = Date.now() + LOOK_AGAIN;
        continue;
      }
      let words = run.news;
      try {
        const { count: n, state } = await get(`${of.path}/arrivals`, { ...ask(filters), marker: run.reply.marker }, mine.signal);
        if (mine.signal.aborted) return;
        if (n && followArrivals?.()) {
          restoring = place();
          reload();
          return;
        }
        if (n) words = state === "exact" ? many(n, of.fresh) : `${count(n)}+ ${of.fresh[1]}`;
      } catch (error) {
        if (mine.signal.aborted || abandon(error)) return;
        if (error.code === "list_expired") words = "This list is from before a restart";
        // Anything else may be over the next time.
      }
      run.due = Date.now() + LOOK_AGAIN;
      if (words === run.news) continue;
      run.news = words;
      redraw(() => news.replaceChildren(words, button("Load again", () => { reload(); scrollTo(0, 0); }, { cls: "link", name: "load again" })));
    }
  }

  function pause() {
    clearTimeout(pending);
    live?.stop.abort();
    live = undefined;
  }

  function resume() {
    if (live || ctx.signal.aborted) return;
    if (needsRefresh) resetList();
    const stop = new AbortController();
    live = { stop, signal: stop.signal, counting: new Set() };
    if (run.reply) answered?.(run.reply, live.signal);
    if (!run.trouble) look();
    else if (run.reply) {
      tally(); // the rows stopped, and the counts of what is there go on
      watch();
    }
  }

  function resetList() {
    // Editing an open item refreshes the same search, even with no boxes ticked.
    if (run && (picks.size || lost || (needsRefresh && run.shown))) restoring = place();
    if (needsRefresh) {
      needsRefresh = false;
      first = undefined;
      picks.clear();
      redraw(() => rows.replaceChildren());
    }
    run = begin();
    news.replaceChildren();
    node.setAttribute("aria-busy", "true");
    if (!rows.children.length) bar.hidden = true;
    drawChips();
    drawCounts();
  }

  function reload() {
    pause();
    resetList();
    resume();
  }

  editEvents.addEventListener("edited", () => {
    needsRefresh = true;
    if (live && node.isConnected) reload();
  }, { signal: ctx.signal });
  ctx.signal.addEventListener("abort", pause);
  reload();
  return { node, pause, resume, reload, marker: () => run.reply?.marker, abandon };
}
