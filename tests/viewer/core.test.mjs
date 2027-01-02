// The shared parts of the page in Node, with a small stand-in for the document. Values are invented.
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const STATIC = new URL("../../src/airsweeper/viewer/static/", import.meta.url);

test("live PCM renders separated stereo and preserves mono after a retune", () => {
  let worklet;
  runInNewContext(readFileSync(new URL("core/live-pcm.js", STATIC), "utf8"), {
    AudioWorkletProcessor: class { port = { postMessage() {} }; },
    registerProcessor: (_name, Processor) => { worklet = new Processor(); },
    currentFrame: 0,
    sampleRate: 48000,
  });
  const render = () => {
    const outputs = [[new Float32Array(128)], [new Float32Array(128), new Float32Array(128)]];
    worklet.process([], outputs);
    return [...outputs[0], ...outputs[1]].map((channel) => [...new Set(channel)]);
  };
  const send = (rate, ...channels) => {
    const stride = 2 * channels.length;
    const data = new ArrayBuffer(5 + stride * rate / 50);
    const frame = new DataView(data);
    frame.setUint8(0, channels.length === 2 ? 0x81 : 1);
    frame.setUint32(1, rate, true);
    for (let i = 5; i < data.byteLength; i += stride) {
      channels.forEach((sample, channel) => frame.setInt16(i + 2 * channel, sample, true));
    }
    worklet.port.onmessage({ data });
  };
  for (let i = 0; i < 3; i++) send(48000, 8192, -16384);
  assert.deepEqual(render(), [[0], [0.25], [-0.5]]);
  send(16000, 4096);
  assert.deepEqual(render(), [[0], [0], [0]], "discard buffered stereo on the rate change");
  for (let i = 0; i < 2; i++) send(16000, 4096);
  assert.deepEqual(render(), [[0.125], [0], [0]]);
});

const mutationObservers = new Set();

class Element extends EventTarget {
  nodeType = 1;
  children = [];
  attributes = new Map();
  dataset = {};
  parent = null;
  style = { setProperty() {} };
  classList = {
    add: (...tokens) => {
      const existing = this.getAttribute("class")?.match(/\S+/g) || [];
      this.setAttribute("class", [...new Set([...existing, ...tokens])].join(" "));
    },
    toggle: (token, force) => {
      const existing = this.getAttribute("class")?.match(/\S+/g) || [];
      const tokens = (force ?? !existing.includes(token))
        ? [...existing, token] : existing.filter((one) => one !== token);
      this.setAttribute("class", [...new Set(tokens)].join(" "));
    },
  };
  constructor(tag) {
    super();
    this.tag = tag;
  }
  append(...nodes) {
    const added = nodes.filter((node) => node instanceof Element);
    for (const node of added) node.parent = this;
    this.children.push(...nodes);
    for (const observer of mutationObservers) observer.added(this, added);
  }
  replaceChildren(...nodes) {
    // A browser blurs a control when its ancestor is detached, even if it is reattached at once.
    if (focused && this.children.some((child) => child instanceof Element && child.contains(focused))) {
      focused = null;
    }
    for (const child of this.children) if (child instanceof Element) child.parent = null;
    this.children = [];
    this.append(...nodes);
  }
  after(node) {
    if (!this.parent) return;
    if (node.parent) node.remove();
    node.parent = this.parent;
    this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, node);
  }
  before(node) {
    if (!this.parent) return;
    if (node.parent) node.remove();
    node.parent = this.parent;
    this.parent.children.splice(this.parent.children.indexOf(this), 0, node);
  }
  insertBefore(node, reference) {
    if (node.parent) node.remove();
    node.parent = this;
    const at = reference ? this.children.indexOf(reference) : -1;
    if (at < 0) this.children.push(node);
    else this.children.splice(at, 0, node);
    return node;
  }
  contains(node) {
    return this === node || this.all().includes(node);
  }
  remove() {
    if (!this.parent) return;
    this.parent.children = this.parent.children.filter((child) => child !== this);
    this.parent = null;
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (name === "value") this.value = String(value);
    if (name.startsWith("data-")) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = String(value);
  }
  removeAttribute(name) {
    this.attributes.delete(name);
    if (name.startsWith("data-")) delete this.dataset[name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())];
  }
  getAttribute(name) {
    return this.attributes.get(name) ?? null;
  }
  get parentNode() {
    return this.parent;
  }
  get nextSibling() {
    if (!this.parent) return null;
    const at = this.parent.children.indexOf(this);
    return at < 0 ? null : this.parent.children[at + 1] ?? null;
  }
  hasAttribute(name) {
    return this.attributes.has(name);
  }
  getBoundingClientRect() {
    return { top: 0, bottom: 10, left: 0, right: 10 };
  }
  get id() {
    return this.getAttribute("id") ?? "";
  }
  get open() {
    return this.attributes.has("open");
  }
  set open(value) {
    if (value) this.setAttribute("open", "");
    else this.removeAttribute("open");
  }
  get hidden() {
    return this.attributes.has("hidden");
  }
  set hidden(value) {
    if (value) this.setAttribute("hidden", "");
    else this.removeAttribute("hidden");
  }
  get isConnected() {
    return this === document.body || Boolean(this.parent?.isConnected);
  }
  get textContent() {
    return this.children.map((child) => child.textContent ?? child).join("");
  }
  set textContent(text) {
    this.children = [text];
  }
  all() {
    return this.children.filter((child) => child instanceof Element).flatMap((child) => [child, ...child.all()]);
  }
  // Only the forms that the shared parts use: tags and attributes, with ancestors and lists.
  matches(query) {
    return query.split(",").some((one) => {
      const selector = one.trim();
      if (selector === ":hover") return false; // This stand-in has no pointer.
      if (selector === ":focus-within") return this.contains(document.activeElement);
      const steps = selector.replace(/:not\(.*?\)/g, "").split(/\s+/);
      const own = (el, step) => {
        const match = /^([a-z0-9]*)(?:#(\w+))?((?:\.[\w-]+)*)(?:\[([\w-]+)(?:=(\w+))?\])?$/.exec(step);
        if (!match) return false;
        const [, tag, id, classes, attribute, value] = match;
        if ((tag && el.tag !== tag) || (id && el.id !== id)) return false;
        const tokens = (el.getAttribute("class") || "").split(/\s+/);
        if (classes && !classes.slice(1).split(".").every((name) => tokens.includes(name))) return false;
        return !attribute || (value ? el.getAttribute(attribute) === value : el.attributes.has(attribute));
      };
      if (!own(this, steps.pop())) return false;
      let up = this.parent;
      for (const step of steps.reverse()) {
        while (up && !own(up, step)) up = up.parent;
        if (!up) return false;
      }
      return true;
    });
  }
  querySelectorAll(query) {
    return this.all().filter((el) => el.matches(query));
  }
  querySelector(query) {
    return this.querySelectorAll(query)[0] ?? null;
  }
  closest(query) {
    return this.matches(query) ? this : (this.parent?.closest(query) ?? null);
  }
  focus() {
    if (this.isConnected) focused = this;
  }
  blur() {
    if (focused === this) focused = null;
  }
  showModal() {
    this.open = true;
  }
  close() {
    this.open = false;
    this.dispatchEvent(new Event("close"));
  }
}

let focused = null;
globalThis.document = Object.defineProperty(new EventTarget(), "activeElement", {
  get: () => (focused?.isConnected ? focused : document.body), // removing the focused control loses the focus
});
Object.assign(document, {
  body: new Element("body"),
  head: new Element("head"),
  createElement: (tag) => new Element(tag),
  createElementNS: (_, tag) => new Element(tag),
  getElementById: (id) => document.body.all().find((el) => el.id === id) ?? null,
  querySelector: (query) => document.body.querySelector(query),
  querySelectorAll: (query) => document.body.querySelectorAll(query),
});
globalThis.FormData = class {
  constructor(form) {
    this.fields = form.querySelectorAll("input").map((input) => [input.getAttribute("name"), input.value]);
  }
  get(name) {
    return this.fields.find(([key]) => key === name)?.[1] ?? null;
  }
  [Symbol.iterator]() {
    return this.fields[Symbol.iterator]();
  }
};
// The stand-in has no layout, so its elements never deliver resize notifications.
globalThis.ResizeObserver = class {
  observe(target) {
    assert.ok(target instanceof Element);
  }
  disconnect() {}
};
Object.defineProperty(globalThis, "localStorage", { value: { getItem: () => null, setItem() {} } });

const load = (path) => import(new URL(path, STATIC));
const { change, link, parse } = await load("core/address.js");
const time = await load("core/time.js");
const { mhz } = await load("core/format.js");
const { confirm, edit } = await load("core/dialog.js");
const { redraw } = await load("core/focus.js");
const { h } = await load("core/dom.js");
const { button, field, partyChip } = await load("core/parts.js");
const { region } = await load("core/states.js");

const settle = () => new Promise((done) => setTimeout(done));

test("search autocomplete splits transcript_state comma lists and keeps quoted values whole", async (t) => {
  const { completeQuery } = await load("core/search-complete.js");
  const states = ["done", "no_speech", "failed", "waiting", "not_allowed"];
  t.mock.method(globalThis, "fetch", async (path) => {
    assert.equal(path, "/api/v1/search/fields");
    return Response.json({ names: [], types: { p25: ["opcode"] }, exact: ["opcode"], enums: { transcript_state: states } });
  });
  const view = h("div");
  const box = h("input", { type: "search" });
  view.append(box);
  document.body.append(view);
  const stop = new AbortController();
  const previousWindow = globalThis.window;
  globalThis.window = { innerHeight: 800 };
  completeQuery(box, stop.signal);
  const list = view.querySelectorAll("span").find((el) => el.getAttribute("role") === "listbox");
  const ask = async (text, caret = text.length) => {
    box.value = text;
    box.selectionStart = box.selectionEnd = caret;
    box.focus();
    box.dispatchEvent(new Event("input", { bubbles: true }));
    await settle();
    return { hidden: list.hidden, options: list.children.map((row) => row.textContent) };
  };
  try {
    assert.deepEqual(await ask("transcript_state:done,f"), {
      hidden: false, options: ["transcript_state:done,failed"],
    });
    assert.deepEqual(await ask("-transcript_state:done,f"), {
      hidden: false, options: ["-transcript_state:done,failed"],
    });
    assert.deepEqual(await ask('transcript_state:"done,f"'), { hidden: true, options: [] });
    assert.deepEqual(await ask("transcript_state:fa"), {
      hidden: false, options: ["transcript_state:failed"],
    });
    assert.deepEqual(await ask("has:audio,au"), { hidden: true, options: [] });
    assert.deepEqual(await ask("has:au"), { hidden: false, options: ["has:audio"] });
    assert.deepEqual(await ask("transcript_state:done,"), {
      hidden: false, options: states.map((state) => `transcript_state:done,${state}`),
    });
  } finally {
    stop.abort();
    view.remove();
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test("search autocomplete qualifies decoder field numeric comparisons", async (t) => {
  const { completeQuery } = await load("core/search-complete.js");
  const states = ["done", "no_speech", "failed", "waiting", "not_allowed"];
  t.mock.method(globalThis, "fetch", async (path) => {
    assert.equal(path, "/api/v1/search/fields");
    return Response.json({ names: [], types: { p25: ["opcode"] }, exact: ["opcode"], enums: { transcript_state: states } });
  });
  const view = h("div");
  const box = h("input", { type: "search" });
  view.append(box);
  document.body.append(view);
  const stop = new AbortController();
  const previousWindow = globalThis.window;
  globalThis.window = { innerHeight: 800 };
  completeQuery(box, stop.signal);
  const list = view.querySelectorAll("span").find((el) => el.getAttribute("role") === "listbox");
  const ask = async (text, caret = text.length) => {
    box.value = text;
    box.selectionStart = box.selectionEnd = caret;
    box.focus();
    box.dispatchEvent(new Event("input", { bubbles: true }));
    await settle();
    return { hidden: list.hidden, options: list.children.map((row) => row.textContent) };
  };
  try {
    assert.deepEqual(await ask("opcode"), {
      hidden: false,
      options: ["opcode=", "field.opcode>=", "field.opcode<=", "field.opcode>", "field.opcode<"],
    });
    assert.deepEqual(await ask("field.op"), {
      hidden: false,
      options: ["field.opcode=", "field.opcode>=", "field.opcode<=", "field.opcode>", "field.opcode<"],
    });
  } finally {
    stop.abort();
    view.remove();
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test("a small complete waterfall level needs one paint per adjustment, including ragged edges", async (t) => {
  const { tileReader } = await load("core/waterfall.js");
  const level = { rows: 5, bins: 3, row_seconds: 2, bin_hz: 4, low_hz: 102, planes: ["mean", "peak"] };
  const loadView = tileReader("/spectrum", { levels: [level], tile: 2 });
  let requests = 0;
  t.mock.method(globalThis, "fetch", async (path) => {
    requests++;
    const [plane, row, col] = path.split("/").slice(-3);
    const rows = Math.min(2, 5 - 2 * row), columns = Math.min(2, 3 - 2 * col);
    const about = { rows, columns, first_row_second: 1 + 4 * row, low_hz: 102 + 8 * col,
      row_seconds: 2, bin_hz: 4, level_low: -100, level_step: 0.5 };
    const bytes = Uint8Array.from({ length: rows * columns }, (_, i) =>
      (plane === "peak" ? 100 : 0) + 6 * row + 2 * col + 3 * Math.floor(i / columns) + i % columns);
    return new Response(bytes, { headers: { signal: JSON.stringify(about) } });
  });
  async function read(plane) {
    const tiles = [];
    await loadView({ t0: 0, t1: 10, f0: 100, f1: 112 }, new AbortController().signal, (tile) => tiles.push(tile), plane);
    assert.equal(tiles.length, 1, "the complete level still needs separate tile paints");
    return tiles[0];
  }
  const first = await read("mean");
  assert.deepEqual([...first.bytes], Array.from({ length: 15 }, (_, i) => i));
  assert.deepEqual(first.about, { rows: 5, columns: 3, first_row_second: 1, low_hz: 102,
    row_seconds: 2, bin_hz: 4, level_low: -100, level_step: 0.5 });
  assert.equal((await read("mean")).bytes, first.bytes, "reusing a level should not invalidate its R8 texture");
  assert.equal(requests, 6);
  assert.deepEqual([...(await read("peak")).bytes], Array.from({ length: 15 }, (_, i) => 100 + i));
});

test("passive bit operations use complete octets and distinguish candidate checks", async () => {
  const { transform, annotate, matches } = await load("core/bit-bench.js");
  const digits = [..."123456789"].map((c) => c.charCodeAt(0).toString(2).padStart(8, "0")).join("");
  assert.deepEqual(matches(digits + "11110100"), ["CRC-8/SMBUS"]);
  assert.ok(matches(digits + "0011000111000011").includes("CRC-16/XMODEM"));
  assert.deepEqual(matches(digits + "1111010"), []);
  assert.equal(annotate("00111111", "A:4h B:4s"), "A = 0x3 · B = -1");
  assert.throws(() => annotate("000", "A:4h"), /Not enough/);
  assert.equal(transform("00000001", "Reflect bytes"), "10000000");
  assert.equal(transform("010011", "Differential"), "11010");
  assert.equal(transform("0110", "Manchester"), "01");
  assert.throws(() => transform("11", "Manchester"), /opposite/);
  assert.equal(transform(transform(digits, "PN9"), "PN9"), digits);
});

test("the hex inspector renders bytes, spans and hands exact bits to Bit Bench", async () => {
  const { hexInspector } = await load("core/hex-inspector.js");
  let bits;
  const view = hexInspector("41424344", {
    spans: [
      { start: 0, end: 2, name: "header", label: "Header", group: "header" },
      { start: 2, end: 4, name: "payload", label: "Payload", group: "payload" },
    ],
    name: "invented",
    onOpenBitBench: (value) => { bits = value; },
  });
  assert.match(view.textContent, /4 bytes · 32 bits/);
  assert.match(view.textContent, /0000/);
  const hex = view.querySelectorAll("span").filter((el) => el.getAttribute("data-kind") === "hex");
  assert.deepEqual(hex.map((el) => el.textContent), ["41", "42", "43", "44"]);
  assert.deepEqual(hex.map((el) => el.getAttribute("data-group")), ["header", "header", "payload", "payload"]);
  const ascii = view.querySelectorAll("span").filter((el) => el.getAttribute("data-kind") === "ascii");
  assert.deepEqual(ascii.map((el) => el.textContent), ["A", "B", "C", "D"]);
  const readout = view.querySelectorAll("p").find((el) => el.getAttribute("aria-live") === "polite");
  const classes = (el) => (el.getAttribute("class") || "").split(/\s+/);
  hex[0].dispatchEvent(new Event("pointerenter"));
  assert.ok(classes(ascii[0]).includes("is-hover"), "hovering hex did not highlight its ASCII byte");
  assert.match(readout.textContent, /Offset 0000 · dec 65 · hex 41 · bin 01000001/);
  hex[0].dispatchEvent(new Event("pointerleave"));
  ascii[1].dispatchEvent(new Event("pointerenter"));
  assert.ok(classes(hex[1]).includes("is-hover"), "hovering ASCII did not highlight its hex byte");
  assert.match(readout.textContent, /Offset 0001 · dec 66 · hex 42 · bin 01000010 · Header/);
  hex[1].dispatchEvent(new Event("pointerleave"));
  const pill = view.querySelectorAll("button").find((el) => el.getAttribute("data-span") === "0");
  assert.ok(pill, "the span legend is missing");
  assert.match(pill.getAttribute("aria-label"), /Header/);
  pill.dispatchEvent(new Event("pointerenter"));
  assert.ok(classes(pill).includes("is-active"));
  assert.ok(classes(hex[1]).includes("is-span-hover"));
  assert.match(readout.textContent, /Span Header/);
  const selected = () => hex.filter((el) => classes(el).includes("is-selected"))
    .map((el) => el.getAttribute("data-offset"));
  hex[1].dispatchEvent(new Event("pointerdown"));
  hex[3].dispatchEvent(new Event("pointerenter"));
  document.dispatchEvent(new Event("pointerup"));
  assert.deepEqual(selected(), ["1", "2", "3"], "forward drag lost a byte");
  hex[3].dispatchEvent(new Event("pointerdown"));
  hex[1].dispatchEvent(new Event("pointerenter"));
  document.dispatchEvent(new Event("pointerup"));
  assert.deepEqual(selected(), ["1", "2", "3"], "backward drag lost both endpoints");
  const open = view.querySelectorAll("button").find((el) => el.textContent === "Open in Bit Bench");
  assert.ok(open, "the Bit Bench button is missing");
  open.dispatchEvent(new Event("click"));
  assert.equal(bits, "01000001010000100100001101000100");
});

test("the detail summary toggles to the exact disclosed item JSON", async () => {
  const panel = await load("panel/summary.js");
  const found = {
    key: "a".repeat(64), recording: "b".repeat(32), kind: "message", type: "Example",
    encrypted: false, reason: null, identities: [], texts: [{ part: "message", text: "Invented words" }],
    transcripts: [], corrections: [], heard: [], call: [], signal: [], position: [], readings: [],
    source: [], runs: [], raw: "4142",
    spans: [
      { start: 0, end: 1, name: "header", label: "Header", group: "header" },
      { start: 1, end: 2, name: "payload", label: "Payload", group: "payload" },
    ],
    checks: { payload: [], corrected: [], certainty: [], other: [] }, fields: [], setup: [],
  };
  const view = await panel.default.render({ key: found.key, rec: found.recording }, {
    load: async () => found, moreActions() {}, head() {}, signal: new AbortController().signal,
  });
  const jsonPanel = view.querySelectorAll("div").find((el) => el.getAttribute("class") === "json-panel");
  assert.equal(jsonPanel.hidden, true);
  const json = view.querySelectorAll("button").find((b) => b.textContent === "JSON");
  const structured = view.querySelectorAll("button").find((b) => b.textContent === "Structured");
  json.dispatchEvent(new Event("click"));
  assert.equal(jsonPanel.hidden, false);
  assert.equal(json.getAttribute("aria-pressed"), "true");
  const shown = JSON.parse(jsonPanel.querySelector("pre").textContent);
  assert.deepEqual(shown, found);
  structured.dispatchEvent(new Event("click"));
  assert.equal(jsonPanel.hidden, true);
  assert.equal(structured.getAttribute("aria-pressed"), "true");
});

test("the waterfall uses logical pixels without a display scale", async () => {
  const { painter, WIDTH, HEIGHT } = await load("core/waterfall.js");
  let cleared;
  const canvas = { getContext: () => ({ clearRect(...bounds) { cleared = bounds; } }) };
  const create = document.createElement;
  document.createElement = (tag) => tag === "canvas" ? canvas : create(tag);
  try {
    painter(canvas)(null);
    assert.deepEqual(cleared, [0, 0, WIDTH, HEIGHT]);
    assert.deepEqual([canvas.width, canvas.height], [WIDTH, HEIGHT]);
  } finally { document.createElement = create; }
});

test("the workbench requests the linked sample interval", { timeout: 2500 }, async (t) => {
  const { default: screen } = await load("screens/workbench.js");
  const recording = "a".repeat(32), key = "b".repeat(64);
  const address = parse(link("workbench", { filters: { recording, key, first: 25_000_000, samples: 32_000 } }));
  const view = h("div");
  document.body.append(view);
  const make = document.createElement;
  t.mock.method(document, "createElement", (tag) => {
    const node = make(tag);
    if (tag === "canvas") node.getContext = () => ({ clearRect() {} });
    return node;
  });
  const rate = 2_400_000;
  let requested;
  const overlay = new Promise((resolve) => { requested = resolve; });
  t.mock.method(globalThis, "fetch", async (path) => {
    if (path.includes("/overlay-source?")) return Response.json({
      recording, rate, seconds: 90, start: "2025-01-01T00:00:00Z", storage: false,
      low_hz: 149_000_000, high_hz: 151_000_000,
      item: { key, second: 24, freq_hz: 150_000_000, kind: "signal", title: "Example" },
    });
    requested(new URLSearchParams(path.split("?")[1]));
    return Response.json({ mode: "items", items: [] });
  });
  try {
    screen.render(view, { ...address, signal: new AbortController().signal, head: () => [] });
    const params = await overlay;
    assert.deepEqual(["first", "stop"].map((name) => Math.round(Number(params.get(name)) * rate)),
      [25_000_000, 25_032_000], "workbench ignored the linked sample interval");
  } finally {
    screen.leave(view);
    view.remove();
  }
});

test("live processing distinguishes an unknown sample loss count from zero", async (t) => {
  const { default: screen } = await load("screens/live.js");
  const { default: strip } = await load("core/recording-strip.js");
  const zone = h("select", { id: "zone" });
  const view = h("div");
  document.body.append(zone, view);
  t.mock.timers.enable({ apis: ["setInterval", "setTimeout"] });
  const make = document.createElement;
  t.mock.method(document, "createElement", (tag) => {
    const node = make(tag);
    if (tag === "canvas") node.getContext = () => ({ clearRect() {} });
    return node;
  });
  let recording;
  t.mock.method(globalThis, "fetch", async (path) => Response.json(
    path === "/api/v1/live" ? { available: true, radios: [], recordings: [] }
      : path.endsWith("/saved") ? { recordings: [] } : { recording }));
  strip.start(h("div"));
  try {
    for (const [state, dropped, expected] of [
      ["complete", null, "Dropped samples: not counted"],
      ["partial", null, "Dropped samples: not counted"],
      ["complete", undefined, "Dropped samples: not counted"],
      ["complete", 0, "Dropped samples: 0"],
      ["complete", 17, "Dropped samples: 17"],
    ]) {
      recording = { state, dropped, radio: "Test", hz: 100_000_000, mode: "nfm",
        asked: "2026-01-01T00:00:00Z", recorded_s: 4, parts: ["clip"], processing: [{ state: "queued" }] };
      screen.render(view, { ...parse("#/live?processing=clip"), signal: new AbortController().signal, head: () => [] });
      await new Promise(setImmediate);
      assert.ok(view.textContent.includes("Part 1: queued"), "live processing did not load");
      assert.ok(view.textContent.includes(expected), "live processing did not distinguish counted from unknown sample loss");
      screen.leave(view);
      view.replaceChildren();
    }
  } finally {
    screen.leave(view);
    view.remove();
    zone.remove();
    document.getElementById("recording-status").remove();
  }
});

test("a link keeps every filter, the sort, the tab and the open item", () => {
  const address = {
    screen: "search",
    filters: {
      kind: ["message", "call"], check: "failed", encrypted: false, live: true, strength: 0,
      q: 'a "phrase" & b=c#d?e+f/50% ü', "field:slot": ["2"], from: "2030-10-27T01:30:00+01:00",
    },
    tab: "list", sort: "-t", item: { key: "ab12", rec: "cd34" },
  };
  const found = parse(link("search", address));
  assert.deepEqual({ ...found, filters: { ...found.filters } }, {
    ...address,
    filters: {
      kind: ["message", "call"], check: ["failed"], encrypted: ["false"], live: ["true"], strength: ["0"],
      q: ['a "phrase" & b=c#d?e+f/50% ü'], "field:slot": ["2"], from: ["2030-10-27T01:30:00+01:00"],
    },
  });
  assert.equal(link(found.screen, found), link("search", address));
});

test("moving a result to another screen changes only what is named", () => {
  const messages = parse("#/messages?check=failed&kind=pager&kind=text&sort=t&item=ab12");
  const search = parse(link("search", change(messages, { item: undefined, filters: { q: "pump" } })));
  assert.deepEqual({ ...search.filters }, { check: ["failed"], kind: ["pager", "text"], q: ["pump"] });
  assert.equal(search.sort, "t");
  assert.equal(search.item, undefined);
  assert.deepEqual(change(messages, { filters: { check: [] } }).filters.kind, ["pager", "text"]);
});

test("a filter may have the name of something every object has", () => {
  for (const name of ["constructor", "toString", "hasOwnProperty", "__proto__"]) {
    const address = `#/search?${name}=example&${name}=second&q=pump`;
    const found = parse(address);
    assert.deepEqual(Object.entries(found.filters), [[name, ["example", "second"]], ["q", ["pump"]]]);
    assert.equal(link("search", found), address);
    assert.equal(link("search", change(found, { filters: { q: "" } })), `#/search?${name}=example&${name}=second`);
  }
  const { filters } = change(parse("#/search?q=pump"), { filters: { check: "failed" } });
  assert.equal(filters.constructor, undefined);
});

test("a filter that a link cannot hold is an error, not a loss", () => {
  assert.throws(() => link("search", { filters: { range: { low: 1 } } }), /"range"/);
  assert.throws(() => link("search", { filters: { low: Number.NaN } }), /"low"/);
  assert.throws(() => link("search", { filters: { sort: "t" } }), /"sort"/);
  assert.equal(link("search", { filters: { q: "", kind: [], low: null, high: undefined } }), "#/search");
});

test("a copied frequency is exact", () => {
  assert.equal(mhz(153_025_000), "153.025 MHz");
  assert.equal(mhz(433_920_001), "433.920001 MHz");
});

test("one instant reads differently in each zone, and the zone is named", () => {
  const summer = "2030-06-07T18:00:00Z";
  time.setZone("Europe/London");
  assert.equal(time.full(summer, Date.parse(summer)), "Fri 7 Jun, 19:00:00 BST");
  assert.equal(time.full("2030-12-07T18:00:00Z", Date.parse(summer)), "Sat 7 Dec, 18:00:00 GMT");
  assert.equal(time.dateOf("2030-06-07T23:30:00Z"), "2030-06-08");
  time.setZone("UTC");
  assert.equal(time.full(summer, Date.parse(summer)), "Fri 7 Jun, 18:00:00 UTC");
  assert.match(time.full(summer, Date.parse("2031-01-01T00:00Z")), /2030/);
});

test("the hour that happens twice, and the hour that does not happen", () => {
  time.setZone("Europe/London");
  const [first, second] = ["2030-10-27T00:30:00Z", "2030-10-27T01:30:00Z"].map((t) => Date.parse(t));
  assert.deepEqual(time.moments("2030-10-27T01:30"), [first, second]);
  assert.deepEqual([time.time(first), time.time(second)], ["01:30:00 BST", "01:30:00 GMT"]);
  assert.equal(time.time("2030-10-27T02:30:00Z"), "02:30:00");
  assert.deepEqual(time.moments("2030-03-31T01:30"), []);
  assert.equal(time.moment("2030-03-31T01:30"), Date.parse("2030-03-31T01:30:00Z"));
  const hours = (date) => (time.day(date)[1] - time.day(date)[0]) / 3600e3;
  assert.deepEqual(["2030-10-27", "2030-03-31", "2030-06-07"].map(hours), [25, 23, 24]);
  time.setZone("UTC");
  assert.equal(hours("2030-10-27"), 24);
});

/** A page with one row, whose button opens a dialog. */
function page(run, label = "Name it") {
  const view = h("div", { id: "view" });
  const draw = (text) => view.replaceChildren(h("h1", {}, "Example"), h("div", { "data-key": "k1" }, button(text, run, { name: "name" })));
  document.body.replaceChildren(view);
  draw(label);
  view.querySelector("button").focus();
  return { view, draw };
}
const click = (el) => el.dispatchEvent(new Event("click"));
const named = (box, text) => box.querySelectorAll("button").find((b) => b.textContent === text || b.getAttribute("aria-label") === text);

/** What a browser does for Enter in a one-line box: press the first submit button of the form. */
async function enter(box) {
  const form = box.querySelector("form");
  const first = form.querySelectorAll("button").find((b) => (b.getAttribute("type") ?? "submit") === "submit");
  const event = new Event(first.disabled ? "ignored" : "submit", { cancelable: true });
  if (first.textContent === "Save") form.dispatchEvent(event);
  else click(first);
  await settle();
}

test("Enter saves, and the focus returns to a control that was drawn again", async () => {
  const saved = [];
  const { view, draw } = page();
  const box = edit({
    title: "Name EX-101", body: field("Name", { name: "name" }),
    onSave: async ({ name }) => { saved.push(name); draw("Rename"); },
  });
  const input = box.querySelector("input");
  assert.equal(document.activeElement, input);
  assert.equal(document.getElementById(box.getAttribute("aria-labelledby")).textContent, "Name EX-101");
  input.value = "Example beacon";
  await enter(box);
  assert.deepEqual(saved, ["Example beacon"]);
  assert.equal(box.isConnected, false);
  assert.equal(document.activeElement, view.querySelector("button"));
  assert.equal(document.activeElement.textContent, "Rename");
});

test("a scoped talkgroup rename sends the exact stored value as was", async (t) => {
  const asked = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    asked.push([url, JSON.parse(options.body)]);
    return Response.json({ id: "change-1", counts: { done: 1, failed: 0, held: 0 }, summary: "1 changed", attempts: [] });
  });
  const rename = async (who, value) => {
    document.body.replaceChildren(partyChip(who, { role: "group", writable: true }));
    click(named(document.body, who.name ? "Rename" : "Name"));
    const box = document.querySelector("dialog");
    assert.ok(box, "the inline control opened a dialog");
    box.querySelector("input").value = value;
    await enter(box);
    assert.equal(box.isConnected, false);
  };
  // The scoped identity only has an unscoped fallback name, so its exact stored value is null.
  await rename({
    id: "dmr-group:sys%3A72:EX-TG1", scheme: "dmr-group", value: "EX-TG1",
    network: "sys:72", name: "Fallback name", stored: null,
  }, "Scoped name");
  // An exact scoped name is the value the optimistic check must send.
  await rename({
    id: "dmr-group:sys%3A72:EX-TG1", scheme: "dmr-group", value: "EX-TG1",
    network: "sys:72", name: "Scoped name", stored: "Scoped name",
  }, "Renamed again");
  assert.deepEqual(asked.map(([url, body]) => [url, body.kind, body.subject, body.value, body.was]), [
    ["/api/v1/changes", "name", "dmr-group:sys%3A72:EX-TG1", "Scoped name", null],
    ["/api/v1/changes", "name", "dmr-group:sys%3A72:EX-TG1", "Renamed again", "Scoped name"],
  ]);
});

test("a delayed dialog close leaves focus on the next control", () => {
  const { view } = page();
  const calls = button("Calls", () => {});
  view.append(calls);
  const box = edit({ title: "Choose a time range", body: field("From", { name: "from" }) });
  // Escape returns focus before the browser delivers the close event. Tab can arrive in between.
  box.open = false;
  view.querySelector("button").focus();
  calls.focus();
  box.dispatchEvent(new Event("close"));
  assert.equal(box.isConnected, false);
  assert.equal(document.activeElement, calls, "delayed close stole focus from Calls");
});

test("Cancel, Close and Escape save nothing", async () => {
  for (const leave of [(box) => click(named(box, "Cancel")), (box) => click(named(box, "Close")), (box) => box.close()]) {
    const { view } = page();
    const box = edit({ title: "Name EX-101", body: field("Name", { name: "name" }), onSave: () => assert.fail("saved") });
    leave(box);
    await settle();
    assert.equal(box.isConnected, false);
    assert.equal(document.activeElement, view.querySelector("button"));
  }
});

test("a failed save keeps the dialog, the typed value and the reason, and can be tried again", async () => {
  page();
  let reject;
  let saves = 0;
  const box = edit({
    title: "Name EX-101", body: field("Name", { name: "name" }),
    onSave: () => {
      saves++;
      if (saves === 1) return new Promise((_, no) => { reject = no; });
    },
  });
  const save = named(box, "Save");
  box.querySelector("input").value = "Example";
  save.focus();
  await enter(box);
  // A form submission can arrive even when the submit button cannot be activated.
  const duplicate = new Event("submit", { cancelable: true });
  box.querySelector("form").dispatchEvent(duplicate);
  assert.equal(duplicate.defaultPrevented, true);
  assert.equal(saves, 1);
  assert.equal(save.getAttribute("aria-disabled"), "true", "a pending save must be exposed as unavailable");
  reject(new Error("That name is taken."));
  await settle();
  assert.equal(box.open, true);
  assert.equal(box.querySelector("input").value, "Example");
  assert.match(box.textContent, /That name is taken/);
  assert.equal(save.getAttribute("aria-disabled"), null);
  assert.equal(document.activeElement, save);
  await enter(box);
  assert.equal(saves, 2);
  assert.equal(box.open, false);
});

test("a destructive action is never the default", async () => {
  page();
  const done = [];
  const ask = () => confirm({ title: "Delete the rule?", text: "Its tags go too.", action: "Delete the rule", onConfirm: () => done.push(1) });
  let box = ask();
  assert.equal(document.activeElement, named(box, "Cancel"));
  assert.equal(box.querySelectorAll("button").filter((b) => b.getAttribute("type") !== "button").length, 0);
  click(document.activeElement); // Enter on the focused button
  await settle();
  assert.deepEqual(done, []);
  box = ask();
  click(named(box, "Delete the rule"));
  await settle();
  assert.deepEqual(done, [1]);
  assert.equal(box.open, false);
});

test("the focus waits for a row that is still loading", () => {
  const { view, draw } = page();
  redraw(() => view.replaceChildren(h("h1", {}, "Example")));
  assert.equal(document.activeElement, view.querySelector("h1"));
  redraw(() => draw("Rename"));
  assert.equal(document.activeElement, view.querySelector("button"));
});

test("a part of a page shows only the newest answer, and says why there is none", async () => {
  document.body.replaceChildren(h("div", { id: "view" }));
  const answers = [];
  const ctx = { address: parse("#/search?q=ex-101"), signal: new AbortController().signal, go() {} };
  const part = region(ctx, {
    load: (signal) => new Promise((yes, no) => answers.push({ yes, no, signal })),
    show: (rows) => h("p", {}, rows.join()),
  });
  document.querySelector("#view").append(part.node);
  const says = async (words) => {
    await settle();
    assert.match(part.node.textContent, words);
    assert.match(part.node.textContent, /q: ex-101/);
  };
  part.reload();
  await says(/Loading/);
  part.reload();
  assert.equal(answers[0].signal.aborted, true);
  answers[1].yes(["new"]);
  await says(/new/);
  answers[0].yes(["old"]);
  await says(/new/);
  for (const [state, words] of [["empty", /Nothing matched/], ["no-capture", /Nothing was recorded/], ["indexing", /being indexed/], ["off", /radio computer is off/]]) {
    part.reload();
    answers.at(-1).yes({ state });
    await says(words);
  }
  part.reload();
  answers.at(-1).no(Object.assign(new Error("The database cannot be reached."), { retry: true }));
  await says(/The database cannot be reached.*Try again/);
});

test("a paused result list is refreshed on return after an edit", async (t) => {
  const { resultList } = await load("core/results.js");
  const { edited } = await load("core/editing.js");
  const stop = new AbortController();
  const view = h("div", { id: "view" });
  document.body.replaceChildren(view);
  const asked = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    const [path, query] = url.split("?");
    const filter = JSON.parse(new URLSearchParams(query).get("filter"));
    asked.push([path, filter.has]);
    return Response.json({ items: [], filter, titles: {}, notes: [], after: null });
  });
  const address = parse("#/search?kind=message&has=favourite");
  const list = resultList({ address, signal: stop.signal });
  view.append(list.node);
  const leave = () => { list.pause(); view.replaceChildren(); };
  const back = () => { view.append(list.node); list.resume(); };
  const request = ["/api/v1/search", ["favourite"]];
  try {
    await settle();
    leave();
    back();
    await settle();
    assert.deepEqual(asked, [request], "unchanged Back should keep the list");
    leave();
    edited();
    await settle();
    assert.deepEqual(asked, [request], "a paused list should not run requests off-screen");
    back();
    await settle();
    assert.deepEqual(asked, [request, request], "a paused list was not refreshed after an edit");
  } finally {
    stop.abort();
  }
});

test("undo finds the last hand edit beyond the first history page", async (t) => {
  const { turn } = await load("core/editing.js");
  // The shell arrived after the modules were imported. Notice rendering must still work.
  const notice = h("div", { id: "toast", role: "status", hidden: true });
  document.body.replaceChildren(notice);
  // The service's regular history page contains only automatic or already undone changes.
  const changes = Array.from({ length: 105 }, (_, i) => ({
    id: `change-${i}`, source: i % 2 ? "hand" : "worker", counts: { done: i % 2 ? 0 : 1 },
  }));
  const last = { id: "last-hand-edit", source: "hand", counts: { done: 1 } };
  changes.push(last);
  t.mock.method(globalThis, "fetch", async (url) => {
    if (url === "/api/v1/changes/undo" && !last.counts.done) return Response.json({ id: null });
    if (url === "/api/v1/changes/undo" || url === `/api/v1/changes/${last.id}/undo`) {
      last.counts.done = 0;
      return Response.json({ ...last, summary: "1 of 1 undone", attempts: [] });
    }
    const after = new URL(url, "http://localhost").searchParams.get("after");
    const from = after ? changes.findIndex((one) => one.id === after) + 1 : 0;
    const page = changes.slice(from, from + 100);
    return Response.json({ changes: page, after: from + page.length < changes.length ? page.at(-1).id : null });
  });
  // The toast timer is unrelated to undo and would otherwise hold the test process open.
  t.mock.timers.enable({ apis: ["setTimeout"] });
  await turn(undefined, "undo");
  assert.equal(last.counts.done, 0, "the shortcut missed a hand edit beyond the first history page");
  assert.match(notice.textContent, /1 of 1 undone/);
  const announcement = document.getElementById("toast-status");
  assert.equal(announcement?.getAttribute("role"), "status");
  assert.match(announcement.textContent, /1 of 1 undone/);
  await turn(undefined, "undo");
  assert.match(notice.textContent, /There is nothing to undo/);
  assert.equal(document.getElementById("toast-status"), announcement);
  assert.match(announcement.textContent, /There is nothing to undo/);
});

test("calls selector labels scoped talkgroup choices by their network", async (t) => {
  const { default: screen } = await load("screens/calls.js");
  const north = {
    id: "dmr-group:sys%3A72:EX-TG1", scheme: "dmr-group", value: "EX-TG1", network: "sys:72",
    name: "Shared lamps", stored: null, calls: 1,
  };
  const south = {
    id: "dmr-group:sys%3A73:EX-TG1", scheme: "dmr-group", value: "EX-TG1", network: "sys:73",
    name: "Shared lamps", stored: null, calls: 1,
  };
  const labels = [
    "Shared lamps (EX-TG1) on DMR (sys:72)",
    "Shared lamps (EX-TG1) on DMR (sys:73)",
  ];
  t.mock.method(globalThis, "fetch", async (url) => {
    const path = url.split("?")[0];
    if (path === "/api/v1/calls/choices") {
      return Response.json({ talkgroups: [north, south], radios: [], types: [{ type: "dmr", title: "DMR", calls: 2 }] });
    }
    if (path === "/api/v1/calls/conversations") {
      return Response.json({
        read: [], filter: { kinds: ["call"] }, titles: {}, writable: false, items: [], after: null,
        marker: "example-marker", complete: true, empty: null, captured: true, last_recorded: null,
        notes: [], indexing: false, state: "exact",
      });
    }
    if (path.endsWith("/count") || path.endsWith("/arrivals")) {
      return Response.json({ count: 0, state: "exact", after: null });
    }
    if (path === "/api/v1/summary/channels") return Response.json({ channels: [] });
    if (path === "/api/v1/calls/voices") return Response.json({ writable: false });
    return Response.json({});
  });
  const previous = {
    window: globalThis.window, matchMedia: globalThis.matchMedia, location: globalThis.location,
    scrollY: globalThis.scrollY, innerHeight: globalThis.innerHeight, scrollTo: globalThis.scrollTo,
    documentElement: document.documentElement, MutationObserver: globalThis.MutationObserver,
  };
  globalThis.MutationObserver = class {
    observe() {}
    disconnect() {}
  };
  globalThis.window = { addEventListener() {} };
  globalThis.matchMedia = () => ({ matches: false, addEventListener() {} });
  globalThis.location = { hash: "#/calls" };
  globalThis.scrollY = 0;
  globalThis.innerHeight = 800;
  globalThis.scrollTo = () => {};
  document.documentElement = new Element("html");
  document.documentElement.clientHeight = 800;
  document.documentElement.scrollHeight = 800;
  const stop = new AbortController();
  const view = h("div");
  const bars = ["top", "strip", "player"].map((id) => h("div", { id }));
  document.body.replaceChildren(...bars, view);
  try {
    screen.render(view, { address: parse("#/calls"), signal: stop.signal, head: () => [], go() {} });
    const options = () => view.querySelectorAll("option").map((one) => one.textContent).filter((one) => one.includes("Shared lamps"));
    for (let i = 0; i < 20 && options().length < 2; i++) await settle();
    assert.deepEqual(options(), labels, "suggestions did not include the network");
    const input = view.querySelectorAll("input").find((one) => one.getAttribute("name") === "talkgroup");
    input.value = "EX-TG1";
    input.closest("form").dispatchEvent(new Event("submit", { cancelable: true }));
    const choices = () => view.querySelectorAll("button").filter((one) => one.getAttribute("aria-label")?.startsWith("Use "));
    for (let i = 0; i < 20 && choices().length < 2; i++) await settle();
    assert.deepEqual(choices().map((one) => one.textContent), labels);
    assert.deepEqual(choices().map((one) => one.getAttribute("aria-label")), labels.map((one) => `Use ${one}`));
  } finally {
    try {
      screen.leave(view);
    } finally {
      stop.abort();
      view.remove();
      for (const bar of bars) bar.remove();
      if (previous.window === undefined) delete globalThis.window; else globalThis.window = previous.window;
      if (previous.matchMedia === undefined) delete globalThis.matchMedia; else globalThis.matchMedia = previous.matchMedia;
      if (previous.location === undefined) delete globalThis.location; else globalThis.location = previous.location;
      if (previous.scrollY === undefined) delete globalThis.scrollY; else globalThis.scrollY = previous.scrollY;
      if (previous.innerHeight === undefined) delete globalThis.innerHeight; else globalThis.innerHeight = previous.innerHeight;
      if (previous.scrollTo === undefined) delete globalThis.scrollTo; else globalThis.scrollTo = previous.scrollTo;
      if (previous.documentElement === undefined) delete document.documentElement; else document.documentElement = previous.documentElement;
      if (previous.MutationObserver === undefined) delete globalThis.MutationObserver; else globalThis.MutationObserver = previous.MutationObserver;
    }
  }
});

test("message threads group by recipient or party pair", async () => {
  const { threadKey } = await load("screens/messages.js");
  const who = (role, value) => ({ id: `example::${value}`, role, scheme: "example", value });
  assert.equal(
    threadKey({ type: "pocsag", identities: [who("receiver", "EX-1")] }),
    "pocsag|to|example::EX-1",
  );
  const ab = threadKey({
    type: "dmr-data",
    identities: [who("sender", "EX-1"), who("receiver", "EX-2")],
  });
  assert.equal(ab, "dmr-data|pair|example::EX-1,example::EX-2");
  assert.equal(
    threadKey({ type: "dmr-data", identities: [who("sender", "EX-2"), who("receiver", "EX-1")] }),
    ab,
  );
  assert.notEqual(
    threadKey({ type: "dmr-data", identities: [who("sender", "EX-2"), who("receiver", "EX-3")] }),
    ab,
  );
  assert.equal(
    threadKey({
      type: "tetra",
      identities: [who("sender", "EX-1"), who("group", "EX-G")],
    }),
    "tetra|to|example::EX-G",
  );
  assert.equal(
    threadKey({ type: "aprs", identities: [who("sender", "EX-1")] }),
    "aprs|party|example::EX-1",
  );
  const pskA = threadKey({ type: "psk31", freq_hz: 14_070_000 });
  const pskB = threadKey({ type: "psk31", freq_hz: 14_074_000 });
  assert.equal(pskA, "psk31|freq|14070000");
  assert.equal(threadKey({ type: "psk31", freq_hz: 14_070_000 }), pskA);
  assert.notEqual(pskA, pskB);
});

test("thread section only loads for existing text-bearing messages and frames", async () => {
  const panel = await load("panel/thread.js");
  const calls = [];
  const ctx = (detail, thread) => ({
    signal: new AbortController().signal,
    load: async (url) => {
      calls.push(url);
      if (url.endsWith("/thread")) return thread;
      if (detail instanceof Error) throw detail;
      return detail;
    },
  });
  const missing = Object.assign(new Error("gone"), { status: 404 });
  assert.equal(await panel.default.render({ key: "missing", rec: "r" }, ctx(missing)), null);
  assert.deepEqual(calls, ["/items/missing"]);
  calls.length = 0;
  const frame = { kind: "frame", key: "frame", recording: "r", texts: [] };
  assert.equal(await panel.default.render({ key: "frame", rec: "r" }, ctx(frame)), null);
  assert.deepEqual(calls, ["/items/frame"]);
  calls.length = 0;
  const signal = {
    kind: "signal",
    key: "signal",
    recording: "r",
    texts: [{ part: "message", text: "Example text" }],
  };
  assert.equal(await panel.default.render({ key: "signal", rec: "r" }, ctx(signal)), null);
  assert.deepEqual(calls, ["/items/signal"]);
  calls.length = 0;
  const message = {
    kind: "message",
    key: "message",
    recording: "r",
    texts: [{ part: "message", text: "Example text" }],
  };
  const empty = { several: false, thread: null, items: [] };
  assert.equal(await panel.default.render({ key: "message", rec: "r" }, ctx(message, empty)), null);
  assert.deepEqual(calls, ["/items/message", "/items/message/thread"]);
});

test("item identities give readable kinds and roles", async () => {
  const panel = await load("panel/identities.js");
  const identities = [{ id: "eui64::EX-1", value: "EX-1", scheme: "eui64", role: "join-server", events: 1 }];
  const view = await panel.default.render({ key: "item" }, { load: async () => ({ identities }) });
  const link = view.querySelector("a");
  assert.match(link.getAttribute("aria-label"), /EUI-64/);
  assert.match(link.getAttribute("href"), /eui64%3A%3AEX-1/);
  assert.match(view.textContent, /Join server/);
});

test("unlabelled filters flag missing names without exposing stored values", async (t) => {
  const { describe } = await load("core/results.js");
  const warning = t.mock.method(console, "warn", () => {});
  for (const [key, value] of [["id", "new-kind::EX-1"], ["role", "new-role"], ["field.status", "new-status"]]) {
    assert.doesNotMatch(describe(key, value), /new-/);
  }
  assert.deepEqual(warning.mock.calls.map((call) => call.arguments[0]), [
    "Missing readable name: identity kind", "Missing readable name: role", "Missing readable name: call status",
  ]);
});

test("identity controls include their visible label in the accessible name", async () => {
  const item = { key: "b".repeat(64), rec: "a".repeat(32) };
  const identities = [
    { id: "1", value: "EX-1", scheme: "dmr-radio", role: "source", events: 3 },
    { id: "1", value: "EX-1", scheme: "dmr-radio", role: "sender", events: 3 },
    { id: "2", value: "EX-2", scheme: "dmr-radio", role: "target", events: 1, name: "Lamp" },
  ];
  const ctx = { load: async () => ({ ...item, identities, available: true, writable: true, tags: [] }) };
  const mismatches = [];
  const section = await load("panel/identities.js");
  const view = await section.default.render(item, ctx);
  assert.deepEqual(Array.from(view.querySelectorAll("dt"), (term) => term.textContent), ["Source, Sender", "Target"]);
  assert.equal(view.querySelectorAll("dd").length, 2, "a single row per identity");
  for (const [selector, count] of [["dd button", 2], ["dd a", 4]]) {
    const actions = view.querySelectorAll(selector);
    assert.equal(actions.length, count);
    for (const action of actions) {
      const name = action.getAttribute("aria-label");
      if (!name?.includes(action.textContent)) mismatches.push(`${action.textContent} missing from ${name}`);
    }
  }
  assert.deepEqual(mismatches, [], "visible identity labels missing from accessible names");
});

test("legacy call details retain fields without inventing observations", async () => {
  const { callObservationParts, callParts } = await load("panel/shared/item.js");
  const reply = {
    kind: "call", encrypted: true,
    call: [{ name: "status", label: "Status", value: "encrypted" }],
    fields: [{ name: "dcs_code", label: "DCS code", value: "023", find: "field.dcs_code:023" }],
    readings: [{ name: "ctcss_hz", label: "CTCSS", value: 88.5, unit: "Hz" }],
  };
  const { fields, readings } = structuredClone(reply);
  assert.deepEqual(callParts(reply), { facts: [], fields, readings });
  assert.deepEqual(callObservationParts(reply.call_observation), []);

  const historical = {
    observed_available: null, observed_encrypted: null, restricted: false,
    historical_reason: "accepted_without_observations",
  };
  assert.deepEqual(callObservationParts(historical).map(({ label, value }) => [label, value]), [
    ["Observation history", "Imported without call observations"],
  ]);
});

test("insertions in a reading do not mark all the following words", async () => {
  const { differences } = await load("panel/shared/readings.js");
  assert.deepEqual(differences("carry the lantern", "carry the red lantern"), new Set([2]));
  assert.deepEqual(differences("bring the red lantern", "carry the lantern"), new Set([0]));
});

test("a click above quiet speech does not turn the speech into silence", async () => {
  const { measure } = await import(new URL("core/player-wave.js", STATIC));
  const samples = new Float32Array(24000).fill(0.02);
  samples.fill(1, 0, 160);
  samples.fill(0.002, 8000, 16000);
  const { levels, gaps } = measure(samples, 8000);
  assert.equal(levels.length, 150);
  assert.equal(levels[0], 1);
  assert.ok(Math.abs(levels[50] - 0.002) < 1e-6);
  assert.deepEqual(gaps, [[1.15, 1.85]]);
  assert.deepEqual(measure(samples.subarray(0, 8000), 8000).gaps, []);
  assert.deepEqual(measure(new Float32Array(16000), 8000).gaps, []);
});

test("short pauses and empty buffers leave no gaps to skip", async () => {
  const { measure } = await import(new URL("core/player-wave.js", STATIC));
  const made = new Float32Array(80000).fill(0.5);
  made.fill(0, 16000, 40000);
  made.fill(0, 60000, 62000);
  assert.deepEqual(measure(made, 8000).gaps, [[2.15, 4.85]], "only the long pause is skipped");
  assert.deepEqual(measure(new Float32Array(80000), 8000).gaps, []);
  assert.deepEqual(measure(new Float32Array(0), 8000).gaps, []);
});

test("transcript quality becomes compact pills with full detail", async () => {
  const { transcriptPill, segmentPill } = await load("panel/shared/transcript-quality.js");
  assert.deepEqual(transcriptPill({ state: "done", model: "model-a", version: "1", score: 0 }, "Opening call"), {
    label: "Confidence 0",
    detail: "Opening call: Transcript score 0 (model-a, version 1)",
  });
  assert.equal(transcriptPill({ state: "failed", score: 0 }), null);
  assert.deepEqual(segmentPill({ confidence: 0.625 }), {
    label: "Confidence 0.625",
    detail: "Segment confidence 0.625",
  });
  assert.deepEqual(segmentPill({ confidence: null }), {
    label: "Confidence n/a",
    detail: "Segment confidence not reported",
  });
});

test("calls group by identity and keep row focus across grouped rebuilds", async () => {
  const { conversations } = await load("core/conversations.js");
  const { groupedCalls } = await load("screens/shared/call-groups.js");
  const previous = {
    location: globalThis.location, history: globalThis.history, window: globalThis.window,
    add: globalThis.addEventListener, scrollY: globalThis.scrollY, scrollTo: globalThis.scrollTo,
    observer: globalThis.MutationObserver,
  };
  const view = h("div", { id: "view" });
  document.body.append(view);
  globalThis.location = { hash: "#/calls" };
  globalThis.history = {
    state: null,
    replaceState(state, _title, hash) { this.state = state; if (hash) location.hash = hash; },
  };
  globalThis.window = {};
  globalThis.addEventListener = () => {};
  globalThis.scrollY = 0;
  globalThis.scrollTo = () => {};
  globalThis.MutationObserver = class {
    constructor(callback) {
      this.callback = callback;
      this.targets = [];
      this.records = [];
      this.queued = false;
    }
    observe(target) {
      if (!this.targets.includes(target)) this.targets.push(target);
      mutationObservers.add(this);
    }
    disconnect() {
      this.targets = [];
      this.records = [];
      mutationObservers.delete(this);
    }
    added(target, nodes) {
      if (!nodes.length || !this.targets.includes(target)) return;
      this.records.push({ addedNodes: nodes });
      if (this.queued) return;
      this.queued = true;
      queueMicrotask(() => {
        this.queued = false;
        if (!this.targets.length || !this.records.length) return;
        const records = this.records;
        this.records = [];
        this.callback(records, this);
      });
    }
  };
  const stop = new AbortController();
  const list = h("ul", { class: "rows" });
  try {
    const { startRouter } = await load("core/router.js");
    startRouter({ screens: [], changed() {}, head: () => [] });
    const of = conversations(false);
    const row = (key, to, freq, channel) => of.row({
      key: key.repeat(64), recording: "1".repeat(32), start: "2025-01-01T00:00:00Z",
      seconds: 4, calls: 1, matching: 1, speakers: [], tags: [], members: [], matched: [],
      to, freq_hz: freq, type: "dmr", title: "DMR", channel_name: channel,
      encrypted: false, some_encrypted: false, sound: false,
    });
    const shared = { value: "100", name: "Shared name" };
    const first = row("a", { ...shared, id: "dmr-group::100", scheme: "dmr-group" }, 453_125_000, "Shared channel");
    const second = row("b", { ...shared, id: "dmr-group::100", scheme: "dmr-group" }, 453_125_000, "Shared channel");
    const third = row("c", { ...shared, id: "p25-group::100", scheme: "p25-group" }, 453_225_000, "Shared channel");
    list.append(first, second, third);
    document.body.append(list);
    const grouped = groupedCalls(stop.signal);
    grouped.watch(list);
    grouped.set("talkgroup");
    const headers = () => list.querySelectorAll("h3").map((one) => one.textContent);
    assert.deepEqual(headers(), ["Shared name · 2 loaded", "Shared name · 1 loaded"],
      "distinct talkgroups with the same display label are separate groups");
    grouped.set("channel");
    assert.deepEqual(headers(), ["Shared channel · 2 loaded", "Shared channel · 1 loaded"],
      "distinct channels with the same display label are separate groups");
    const open = (row) => row.querySelector("[data-open]");
    grouped.set("talkgroup");
    const fourth = row("d", { ...shared, id: "dmr-group::100", scheme: "dmr-group" }, 453_125_000, "Shared channel");
    list.append(fourth);
    open(fourth).focus();
    await settle();
    assert.equal(document.activeElement, open(fourth),
      "the observer rebuild keeps focus on the row just loaded by Show more");
    const fifth = row("e", { ...shared, id: "dmr-group::100", scheme: "dmr-group" }, 453_125_000, "Shared channel");
    open(first).focus();
    list.append(fifth);
    await settle();
    assert.equal(document.activeElement, open(first),
      "the observer rebuild keeps focus on the already focused row");
    const outside = h("button", {}, "Outside");
    view.append(outside);
    outside.focus();
    const sixth = row("f", { ...shared, id: "dmr-group::100", scheme: "dmr-group" }, 453_125_000, "Shared channel");
    list.append(sixth);
    await settle();
    assert.equal(document.activeElement, outside,
      "the observer rebuild does not steal focus from elsewhere");
    open(first).focus();
    grouped.set("channel");
    assert.equal(document.activeElement, open(first), "changing grouping keeps the same row control focused");
    grouped.set("");
    assert.equal(document.activeElement, open(first), "ungrouping keeps the same row control focused");
  } finally {
    if (list.parent) list.remove();
    if (view.parent) view.remove();
    stop.abort();
    for (const [name, value] of Object.entries(previous)) {
      const key = { add: "addEventListener", observer: "MutationObserver" }[name] || name;
      if (value === undefined) delete globalThis[key];
      else globalThis[key] = value;
    }
  }
});

test("grouped calls prune detached rows across live-follow refreshes", async () => {
  const { conversations } = await load("core/conversations.js");
  const { groupedCalls } = await load("screens/shared/call-groups.js");
  const previous = {
    location: globalThis.location, history: globalThis.history, window: globalThis.window,
    add: globalThis.addEventListener, scrollY: globalThis.scrollY, scrollTo: globalThis.scrollTo,
    observer: globalThis.MutationObserver,
  };
  globalThis.location = { hash: "#/calls" };
  globalThis.history = {
    state: null,
    replaceState(state, _title, hash) { this.state = state; if (hash) location.hash = hash; },
  };
  globalThis.window = {};
  globalThis.addEventListener = () => {};
  globalThis.scrollY = 0;
  globalThis.scrollTo = () => {};
  globalThis.MutationObserver = class {
    constructor(callback) {
      this.callback = callback;
      this.targets = [];
      this.pending = [];
      this.queued = false;
    }
    observe(target) {
      if (!this.targets.includes(target)) this.targets.push(target);
      mutationObservers.add(this);
    }
    disconnect() {
      this.targets = [];
      this.pending = [];
      mutationObservers.delete(this);
    }
    added(target, nodes) {
      if (!nodes.length || !this.targets.includes(target)) return;
      this.pending.push(...nodes);
      if (this.queued) return;
      this.queued = true;
      queueMicrotask(() => {
        this.queued = false;
        if (!this.targets.length || !this.pending.length) return;
        const added = this.pending;
        this.pending = [];
        this.callback([{ addedNodes: added }], this);
      });
    }
  };
  const stop = new AbortController();
  const view = h("div", { id: "view" });
  const list = h("ul", { class: "rows" });
  document.body.append(view, list);
  try {
    const { startRouter } = await load("core/router.js");
    startRouter({ screens: [], changed() {}, head: () => [] });
    const of = conversations(false);
    const shared = { value: "100", name: "Shared name" };
    const make = (round) => Array.from({ length: 10 }, (_, i) => of.row({
      key: `${round}-${i}`.repeat(64), recording: "1".repeat(32), start: "2025-01-01T00:00:00Z",
      seconds: 4, calls: 1, matching: 1, speakers: [], tags: [], members: [], matched: [],
      to: { ...shared, id: "dmr-group::100", scheme: "dmr-group" }, freq_hz: 453_125_000,
      type: "dmr", title: "DMR", channel_name: "Shared channel",
      encrypted: false, some_encrypted: false, sound: false,
    }));
    list.append(...make(0));
    const grouped = groupedCalls(stop.signal);
    grouped.watch(list);
    const bounded = (label) => {
      const visible = list.querySelectorAll("li.row.conv").length;
      assert.equal(grouped.order.length, visible, `${label}: order holds only visible rows`);
      assert.ok(grouped.order.every((one) => list.contains(one)), `${label}: no detached rows retained`);
    };
    for (let round = 1; round <= 25; round++) {
      list.replaceChildren(...make(round));
      await settle();
      bounded("group none");
    }
    grouped.set("talkgroup");
    bounded("grouped before refresh");
    for (let round = 26; round <= 50; round++) {
      list.replaceChildren(...make(round));
      await settle();
      bounded("talkgroup");
    }
    grouped.set("");
    bounded("ungrouped after refresh");
  } finally {
    if (list.parent) list.remove();
    if (view.parent) view.remove();
    stop.abort();
    for (const [name, value] of Object.entries(previous)) {
      const key = { add: "addEventListener", observer: "MutationObserver" }[name] || name;
      if (value === undefined) delete globalThis[key];
      else globalThis[key] = value;
    }
  }
});

test("seeking a timed word after the queue finishes reopens the displayed call at the word", async (t) => {
  const first = { key: "a".repeat(64), rec: "1".repeat(32) };
  const second = { key: "b".repeat(64), rec: "2".repeat(32) };
  const made = new Map([
    [first.key, { key: first.key, recording: first.rec, audio: "stored", t: "2025-01-01T00:00:00Z",
      seconds: 4, speaker: { value: "EX-1" },
      transcript: { state: "done", text: "first words", segments: [{ start: 0, end: 2, text: "first words" }] } }],
    [second.key, { key: second.key, recording: second.rec, audio: "stored", t: "2025-01-01T00:00:05Z",
      seconds: 4, speaker: { value: "EX-2" },
      transcript: { state: "done", text: "first part second part", segments: [
        { start: 0, end: 1, text: "first part" }, { start: 1, end: 3, text: "second part" }] } }],
  ]);
  const asked = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    asked.push(url);
    const path = new URL(url, "http://viewer.test").pathname;
    const match = /^\/api\/v1\/items\/([^/]+)\/(.*)$/.exec(path);
    assert.ok(match, `unexpected request: ${url}`);
    const [, key, rest] = match;
    if (rest === "conversation") return Response.json({ ...made.get(key), calls: [made.get(key)] });
    if (rest === "audio/state") {
      return Response.json({ original: { state: "available", bytes: 64 },
        cleaned: { state: "not_made", message: "Cleaned sound is not available." } });
    }
    if (rest === "audio") return new Response(new Uint8Array([1, 2, 3]), { headers: { "content-type": "audio/mpeg" } });
    throw new Error(`unexpected request: ${url}`);
  });

  const box = h("div", { id: "player" });
  const zone = h("div", { id: "zone" });
  document.body.append(zone, box);
  const make = document.createElement;
  let audio;
  t.mock.method(document, "createElement", (tag) => {
    const node = make(tag);
    if (tag === "canvas") {
      node.width = 0;
      node.height = 0;
      node.clientWidth = 0;
      node.clientHeight = 0;
      node.getContext = () => ({ clearRect() {}, fillRect() {} });
    }
    if (tag === "audio") {
      Object.assign(node, { paused: true, ended: false, currentTime: 0, duration: 4, error: null, readyState: 4,
        volume: 1, muted: false, playbackRate: 1, defaultPlaybackRate: 1 });
      node.pause = () => { node.paused = true; };
      node.load = () => { node.paused = true; node.ended = false; node.currentTime = 0; };
      node.play = () => { node.paused = false; return Promise.resolve(); };
      audio = node;
    }
    return node;
  });

  const previousWindow = globalThis.window;
  const previousAdd = globalThis.addEventListener;
  const previousFrame = globalThis.requestAnimationFrame;
  const previousCancel = globalThis.cancelAnimationFrame;
  const previousObserver = globalThis.MutationObserver;
  globalThis.window = { AudioContext: undefined };
  globalThis.addEventListener = () => {};
  globalThis.requestAnimationFrame = () => 0;
  globalThis.cancelAnimationFrame = () => {};
  globalThis.MutationObserver = class { observe() {} disconnect() {} };
  const previousStorage = globalThis.sessionStorage;
  if (previousStorage === undefined) {
    const items = new Map();
    globalThis.sessionStorage = {
      getItem: (key) => (items.has(key) ? items.get(key) : null),
      setItem: (key, value) => { items.set(key, String(value)); },
      removeItem: (key) => { items.delete(key); },
    };
  }
  const listKey = "airsweeper-viewer-queue";
  const placeKey = "airsweeper-viewer-place";
  const oldList = sessionStorage.getItem(listKey);
  const oldPlace = sessionStorage.getItem(placeKey);
  sessionStorage.removeItem(listKey);
  sessionStorage.removeItem(placeKey);
  const until = async (check, message) => {
    for (let i = 0; i < 200; i++) {
      if (check()) return;
      await settle();
    }
    assert.fail(message);
  };
  try {
    const { default: player } = await load("core/player.js");
    player.start(box);
    document.dispatchEvent(new CustomEvent("viewer:play", { cancelable: true, detail: { calls: [
      { key: first.key, rec: first.rec, t: "2025-01-01T00:00:00Z", seconds: 4, who: "EX-1" },
      { key: second.key, rec: second.rec, t: "2025-01-01T00:00:05Z", seconds: 4, who: "EX-2" },
    ] } }));
    await until(() => audio.dataset.source?.includes(first.key), "the first call did not load");
    audio.ended = true;
    audio.dispatchEvent(new Event("ended"));
    await until(() => audio.dataset.source?.includes(second.key), "the second call did not load");
    audio.ended = true;
    audio.dispatchEvent(new Event("ended"));
    await until(() => box.querySelectorAll("button").some((node) => node.textContent === "second part"),
      "the second call's words did not appear");
    const word = box.querySelectorAll("button").find((node) => node.textContent === "second part");
    asked.length = 0;
    word.dispatchEvent(new Event("click"));
    await until(() => asked.some((url) => url.includes("/audio?")), "the seek did not load sound");
    await settle();
    assert.ok(audio.dataset.source.includes(second.key), `it played ${audio.dataset.source}, not the displayed call`);
    assert.equal(audio.currentTime, 1, "it did not start at the requested word");
  } finally {
    sessionStorage.removeItem(listKey);
    sessionStorage.removeItem(placeKey);
    if (oldList !== null) sessionStorage.setItem(listKey, oldList);
    if (oldPlace !== null) sessionStorage.setItem(placeKey, oldPlace);
    if (previousStorage === undefined) delete globalThis.sessionStorage;
    else globalThis.sessionStorage = previousStorage;
    box.remove();
    zone.remove();
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
    if (previousAdd === undefined) delete globalThis.addEventListener;
    else globalThis.addEventListener = previousAdd;
    if (previousFrame === undefined) delete globalThis.requestAnimationFrame;
    else globalThis.requestAnimationFrame = previousFrame;
    if (previousCancel === undefined) delete globalThis.cancelAnimationFrame;
    else globalThis.cancelAnimationFrame = previousCancel;
    if (previousObserver === undefined) delete globalThis.MutationObserver;
    else globalThis.MutationObserver = previousObserver;
  }
});

test("every screen, section and action loads", async () => {
  for (const folder of ["screens", "panel", "actions"]) {
    const files = readdirSync(new URL(folder, STATIC)).filter((name) => name.endsWith(".js"));
    assert.ok(files.length);
    for (const name of files) {
      const { default: part } = await load(`${folder}/${name}`);
      assert.notEqual(part, undefined, `${folder}/${name} needs a default export`);
      if (folder === "screens") assert.ok(part.title, name);
    }
  }
});

test("packet diff computes header deltas, field changes, readings and XOR bytes", async () => {
  const { compareItems, hexDiff } = await load("core/packet-diff.js");
  const a = {
    type: "Meshtastic", encrypted: false, raw: "aabbccdd",
    heard: [
      { name: "t", value: "2025-01-01T00:00:10.000Z" },
      { name: "freq_hz", value: 433_000_000 },
      { name: "snr_db", value: 10 },
    ],
    source: [{ name: "type", value: "meshtastic" }],
    fields: [
      { name: "hop_limit", label: "Hop limit", value: 4 },
      { name: "packet_id", label: "Packet id", value: 7 },
      { name: "old_only", label: "Old only", value: "gone" },
    ],
    readings: [{ name: "temperature_C", label: "Temperature C", value: 20, unit: "°C" }],
  };
  const b = {
    type: "Meshtastic", encrypted: true, raw: "aabbccde",
    heard: [
      { name: "t", value: "2025-01-01T00:00:11.200Z" },
      { name: "freq_hz", value: 433_012_500 },
      { name: "snr_db", value: 16 },
    ],
    source: [{ name: "type", value: "meshtastic" }],
    fields: [
      { name: "hop_limit", label: "Hop limit", value: 3 },
      { name: "packet_id", label: "Packet id", value: 7 },
      { name: "new_only", label: "New only", value: "added" },
    ],
    readings: [{ name: "temperature_C", label: "Temperature C", value: 22.5, unit: "°C" }],
  };
  const diff = compareItems(a, b);
  assert.equal(diff.time.deltaSeconds, 1.2);
  assert.equal(diff.frequency.deltaHz, 12_500);
  assert.equal(diff.snr.deltaDb, 6);
  assert.equal(diff.protocol.a, "Meshtastic");
  assert.deepEqual([diff.protection.a, diff.protection.b], ["Clear", "Encrypted"]);
  const status = Object.fromEntries(diff.fields.map((row) => [row.name, row.status]));
  assert.deepEqual(status, { hop_limit: "changed", new_only: "added", old_only: "removed", packet_id: "same" });
  assert.equal(diff.measurements[0].delta, 2.5);
  assert.equal(diff.measurements[0].unit, "°C");
  const bytes = hexDiff(a.raw, b.raw, 0);
  assert.equal(bytes.invalid, false);
  assert.equal(bytes.differing, 1);
  assert.equal(bytes.xorBits, 2);
  assert.equal(bytes.bytes.at(-1).xor, 0x03);
  const shifted = hexDiff(a.raw, b.raw, 1);
  assert.ok(shifted.differing > bytes.differing, "shifting B did not change the aligned bytes");
  assert.equal(hexDiff("zz", "00").invalid, true);
});

test("packet diff includes decoded identities by role", async () => {
  const { compareItems } = await load("core/packet-diff.js");
  const a = {
    type: "Meshtastic", encrypted: false,
    heard: [
      { name: "t", value: "2025-01-01T00:00:10.000Z" },
      { name: "freq_hz", value: 433_000_000 },
    ],
    source: [{ name: "type", value: "meshtastic" }],
    fields: [{ name: "hop_limit", label: "Hop limit", value: 4 }],
    identities: [
      { id: "meshtastic::EX-ONE", scheme: "meshtastic", value: "EX-ONE", role: "sender" },
      { id: "meshtastic::EX-TWO", scheme: "meshtastic", value: "EX-TWO", role: "destination" },
      { id: "aprs::EX-ADDR", scheme: "aprs", value: "EX-ADDR", role: "address" },
    ],
    readings: [{ name: "temperature_C", label: "Temperature C", value: 20, unit: "°C" }],
  };
  const b = {
    ...a,
    identities: [
      { id: "aprs::EX-ONE", scheme: "aprs", value: "EX-ONE", role: "sender" },
      { id: "meshtastic::EX-THREE", scheme: "meshtastic", value: "EX-THREE", role: "destination" },
    ],
  };
  const diff = compareItems(a, b);
  const rows = Object.fromEntries(diff.fields.map((row) => [row.name, row]));
  assert.deepEqual(Object.fromEntries(diff.fields.map((row) => [row.name, row.status])), {
    hop_limit: "same",
    "identity.address": "removed",
    "identity.destination": "changed",
    "identity.sender": "changed",
  });
  assert.equal(rows["identity.sender"].label, "Sender");
  assert.equal(rows["identity.sender"].a.value, "EX-ONE");
  assert.equal(rows["identity.sender"].a.scheme, "meshtastic");
  assert.equal(rows["identity.sender"].b.scheme, "aprs");
  assert.equal(rows["identity.sender"].a.says, "EX-ONE on Meshtastic node");
  assert.equal(rows["identity.sender"].b.says, "EX-ONE on APRS call sign");
  assert.equal(rows["identity.destination"].label, "Destination");
  assert.deepEqual(
    [rows["identity.destination"].a.value, rows["identity.destination"].b.value],
    ["EX-TWO", "EX-THREE"],
  );
  assert.equal(rows["identity.address"].a.value, "EX-ADDR");
  assert.equal(rows["identity.address"].b, undefined);
  assert.equal(diff.measurements[0].delta, 0);
  assert.equal(diff.measurements[0].status, "same");
});

test("packet diff keys repeated identity roles in a stable order", async () => {
  const { compareItems } = await load("core/packet-diff.js");
  const one = {
    identities: [
      { id: "ramses2::B", scheme: "ramses2", value: "EX-B", role: "address" },
      { id: "ramses2::A", scheme: "ramses2", value: "EX-A", role: "address" },
    ],
  };
  const two = {
    identities: [
      { id: "ramses2::A", scheme: "ramses2", value: "EX-A", role: "address" },
      { id: "ramses2::C", scheme: "ramses2", value: "EX-C", role: "address" },
    ],
  };
  const diff = compareItems(one, two);
  assert.deepEqual(diff.fields.map((row) => [row.name, row.status]), [
    ["identity.address.1", "same"],
    ["identity.address.2", "changed"],
  ]);
  assert.equal(diff.fields[0].a.value, "EX-A");
  assert.equal(diff.fields[1].a.value, "EX-B");
  assert.equal(diff.fields[1].b.value, "EX-C");
});

test("packet diff includes extracted position parts and their deltas", async () => {
  const { compareItems } = await load("core/packet-diff.js");
  const a = {
    type: "APRS", encrypted: false,
    heard: [
      { name: "t", value: "2025-01-01T00:00:10.000Z" },
      { name: "freq_hz", value: 144_800_000 },
    ],
    source: [{ name: "type", value: "aprs" }],
    fields: [{ name: "hop_limit", label: "Hop limit", value: 4 }],
    position: [
      { name: "latitude", label: "Latitude", value: 51.5, unit: "°" },
      { name: "longitude", label: "Longitude", value: -0.1, unit: "°" },
      { name: "altitude_m", label: "Height", value: 100, unit: "m" },
      { name: "speed_kmh", label: "Speed", value: 20, unit: "km/h" },
      { name: "course_deg", label: "Course", value: 90, unit: "°" },
      { name: "format", label: "Sent as", value: "APRS" },
    ],
  };
  const b = {
    ...a,
    position: a.position.map((part) => (
      part.name === "latitude" ? { ...part, value: 51.6 } : part
    )),
  };
  const diff = compareItems(a, b);
  const rows = Object.fromEntries(diff.fields.map((row) => [row.name, row]));
  assert.equal(rows["position.latitude"].status, "changed");
  assert.equal(rows["position.latitude"].label, "Latitude");
  assert.equal(rows["position.latitude"].a.value, 51.5);
  assert.equal(rows["position.latitude"].b.value, 51.6);
  assert.ok(Math.abs(rows["position.latitude"].delta - 0.1) < 1e-9);
  assert.equal(rows["position.latitude"].unit, "°");
  assert.equal(rows["position.longitude"].status, "same");
  assert.equal(rows["position.longitude"].delta, 0);
  assert.equal(rows["position.altitude_m"].status, "same");
  assert.equal(rows["position.speed_kmh"].status, "same");
  assert.equal(rows["position.course_deg"].status, "same");
  assert.equal(rows["position.format"].status, "same");
  assert.equal(rows["position.format"].delta, null);
  assert.equal(rows["hop_limit"].status, "same");
  const only = compareItems(a, { ...a, position: a.position.filter((part) => part.name !== "course_deg") });
  const onlyRows = Object.fromEntries(only.fields.map((row) => [row.name, row.status]));
  assert.equal(onlyRows["position.course_deg"], "removed");
});

test("packet diff includes the extracted frame type alongside decoded fields", async () => {
  const { compareItems } = await load("core/packet-diff.js");
  const a = {
    type: "DMR", encrypted: false,
    heard: [
      { name: "t", value: "2025-01-01T00:00:10.000Z" },
      { name: "freq_hz", value: 433_000_000 },
      { name: "frame_type", label: "Frame type", value: "data" },
    ],
    source: [{ name: "type", value: "dmr" }],
    fields: [{ name: "slot", label: "Slot", value: 1 }],
  };
  const b = {
    ...a,
    heard: a.heard.map((part) => (
      part.name === "frame_type" ? { ...part, value: "CSBK" } : part
    )),
  };
  const diff = compareItems(a, b);
  const rows = Object.fromEntries(diff.fields.map((row) => [row.name, row]));
  assert.deepEqual(Object.keys(rows).sort(), ["heard.frame_type", "slot"]);
  assert.equal(rows["heard.frame_type"].status, "changed");
  assert.equal(rows["heard.frame_type"].label, "Frame type");
  assert.equal(rows["heard.frame_type"].a.value, "data");
  assert.equal(rows["heard.frame_type"].b.value, "CSBK");
  assert.equal(rows["slot"].status, "same");
  const same = compareItems(a, a);
  assert.equal(same.fields.find((row) => row.name === "heard.frame_type").status, "same");
});

test("packet diff bounds a huge byte shift to the frame sizes", async () => {
  const { hexDiff } = await load("core/packet-diff.js");
  const started = performance.now();
  const huge = hexDiff("aa", "bb", 10_000);
  const elapsed = performance.now() - started;
  assert.equal(huge.invalid, false);
  assert.equal(huge.bytes.length, 2);
  assert.deepEqual(huge, hexDiff("aa", "bb", 1));
  const negative = hexDiff("aa", "bb", -10_000);
  assert.equal(negative.bytes.length, 2);
  assert.deepEqual(negative, hexDiff("aa", "bb", -1));
  assert.ok(elapsed < 100, `huge shift took ${elapsed} ms`);
});

test("packet diff counts unmatched bytes as differences without an XOR", async () => {
  const { hexDiff } = await load("core/packet-diff.js");
  const added = hexDiff("aa", "aabb");
  assert.equal(added.differing, 1);
  assert.equal(added.xorBits, 0);
  assert.deepEqual(added.bytes[1], { offset: 1, a: null, b: 0xbb, xor: null, differs: true });
  const removed = hexDiff("aabb", "aa");
  assert.equal(removed.differing, 1);
  assert.equal(removed.xorBits, 0);
  assert.deepEqual(removed.bytes[1], { offset: 1, a: 0xbb, b: null, xor: null, differs: true });
  const shifted = hexDiff("aa", "bb", 1);
  assert.equal(shifted.differing, 2);
  assert.equal(shifted.xorBits, 0);
  assert.deepEqual(shifted.bytes.map((one) => [one.offset, one.a, one.b, one.xor, one.differs]), [
    [0, 0xaa, null, null, true],
    [1, null, 0xbb, null, true],
  ]);
});

test("compare with previous follows an empty page cursor to the earlier item", async (t) => {
  const { findPrevious } = await load("panel/summary.js");
  const found = {
    key: "a".repeat(64), recording: "b".repeat(32),
    identities: [{ id: "meshtastic::EX-ONE", scheme: "meshtastic", value: "EX-ONE", role: "sender" }],
    heard: [
      { name: "t", value: "2025-01-01T00:00:10.000Z" },
      { name: "freq_hz", value: 433_000_000 },
    ],
    source: [{ name: "type", value: "meshtastic" }],
  };
  const previous = { key: "c".repeat(64), recording: "d".repeat(32), primary_party: "meshtastic::EX-ONE" };
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    calls.push(url);
    if (calls.length === 1) return Response.json({ items: [], after: "cursor-1", complete: false });
    return Response.json({ items: [previous], after: null, complete: true });
  });
  const result = await findPrevious(found, new AbortController().signal);
  assert.deepEqual(result.item, previous);
  assert.equal(calls.length, 2);
  const first = new URL(calls[0], "https://example.invalid").searchParams;
  const second = new URL(calls[1], "https://example.invalid").searchParams;
  assert.equal(first.get("after"), null);
  assert.equal(second.get("after"), "cursor-1");
  assert.deepEqual(JSON.parse(second.get("filter")), {
    to: "2025-01-01T00:00:10.000Z", routine: true, identities: [{ id: "meshtastic::EX-ONE" }],
    roles: ["device", "sender", "source", "address-0", "address-1", "address-2"],
  });
});

test("compare with previous skips traffic where the primary device is the receiver", async (t) => {
  const { findPrevious } = await load("panel/summary.js");
  const found = {
    key: "a".repeat(64), recording: "b".repeat(32),
    identities: [
      { id: "meshtastic::EX-A", scheme: "meshtastic", value: "EX-A", role: "sender" },
      { id: "meshtastic::EX-B", scheme: "meshtastic", value: "EX-B", role: "receiver" },
    ],
    heard: [
      { name: "t", value: "2025-01-01T00:00:20.000Z" },
      { name: "freq_hz", value: 433_000_000 },
    ],
    source: [{ name: "type", value: "meshtastic" }],
  };
  const reverse = { key: "c".repeat(64), recording: "d".repeat(32), primary_party: "meshtastic::EX-B" };
  const earlier = { key: "e".repeat(64), recording: "f".repeat(32), primary_party: "meshtastic::EX-A" };
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    calls.push(url);
    return Response.json({ items: [reverse, earlier], after: null, complete: true });
  });
  const result = await findPrevious(found, new AbortController().signal);
  assert.deepEqual(result.item, earlier);
  const filter = JSON.parse(new URL(calls[0], "https://example.invalid").searchParams.get("filter"));
  assert.deepEqual(filter.identities, [{ id: "meshtastic::EX-A" }]);
  assert.deepEqual(filter.roles, ["device", "sender", "source", "address-0", "address-1", "address-2"]);
});

test("compare with previous stops following cursors when cancelled or bounded", async (t) => {
  const { findPrevious } = await load("panel/summary.js");
  const found = {
    key: "a".repeat(64), recording: "b".repeat(32), identities: [],
    heard: [
      { name: "t", value: "2025-01-01T00:00:10.000Z" },
      { name: "freq_hz", value: 433_000_000 },
    ],
    source: [{ name: "type", value: "meshtastic" }],
  };
  const stop = new AbortController();
  let calls = 0;
  let cancel = true;
  t.mock.method(globalThis, "fetch", async () => {
    calls += 1;
    if (cancel) stop.abort();
    return Response.json({ items: [], after: "cursor", complete: false });
  });
  assert.deepEqual(await findPrevious(found, stop.signal), { cancelled: true });
  assert.equal(calls, 1);

  cancel = false;
  calls = 0;
  assert.deepEqual(await findPrevious(found, new AbortController().signal), { bounded: true });
  assert.ok(calls > 1 && calls <= 25, `followed ${calls} pages`);
});

test("burst collapsing joins consecutive repeats and uses best SNR", async () => {
  const { burstFacts, burstKey, collapseBursts } = await load("core/bursts.js");
  const row = (t, snr, primary = "lora::EX-BURST", raw_hash = null) =>
    ({ type: "lora", freq_hz: 433_000_000, t, snr_db: snr, primary_party: primary, raw_hash });
  const rows = [
    row("2025-01-01T00:01:41.000Z", 12),
    row("2025-01-01T00:01:40.500Z", 21),
    row("2025-01-01T00:01:40.000Z", 8),
    row("2025-01-01T00:01:20.000Z", 9),
    row("2025-01-01T00:01:39.000Z", 14, null, "abc123"),
  ];
  assert.equal(burstKey(rows[0]), "lora\u0000433000000\u0000lora::EX-BURST");
  const groups = collapseBursts(rows, { windowSeconds: 5 });
  assert.deepEqual(groups.map((group) => group.items.length), [3, 1, 1]);
  assert.equal(groups[0].bestSnr, 21);
  assert.deepEqual(burstFacts(groups[0]), { count: 3, span: "+1.0 s", bestSnr: "21 dB" });
  const fallback = collapseBursts([rows[4], row("2025-01-01T00:01:38.000Z", 3, null, "abc123")]);
  assert.equal(fallback.length, 1);
  assert.equal(fallback[0].items.length, 2);
});

test("burst collapsing keeps rows without an identity or raw digest separate", async () => {
  const { burstKey, collapseBursts } = await load("core/bursts.js");
  const row = (key, t, primary = null, raw_hash = null) =>
    ({ key, type: "signal", freq_hz: 433_000_000, t, snr_db: 10, primary_party: primary, raw_hash });
  const rows = [
    row("a", "2025-01-01T00:00:10.000Z"),
    row("b", "2025-01-01T00:00:10.500Z"),
    row("c", "2025-01-01T00:00:11.000Z"),
  ];
  assert.equal(burstKey(rows[0]), null);
  const groups = collapseBursts(rows, { windowSeconds: 5 });
  assert.equal(groups.length, 3);
  assert.deepEqual(groups.map((group) => group.items.map((item) => item.key)), [["a"], ["b"], ["c"]]);
  const repeated = collapseBursts([
    row("d", "2025-01-01T00:00:12.000Z"),
    row("e", "2025-01-01T00:00:12.500Z"),
    row("f", "2025-01-01T00:00:12.600Z", null, "abc123"),
    row("g", "2025-01-01T00:00:13.000Z", null, "abc123"),
  ]);
  assert.deepEqual(
    repeated.map((group) => group.items.map((item) => item.key)),
    [["d"], ["e"], ["f", "g"]],
  );
});

test("collapsed burst rows keep search grouping headings and item counts", async (t) => {
  const { groupedBy } = await load("screens/search/groups.js");
  const { resultList } = await load("core/results.js");
  const { startRouter } = await load("core/router.js");
  const observers = [];
  const PreviousObserver = globalThis.MutationObserver;
  const previous = Object.fromEntries(["window", "location", "history", "addEventListener", "removeEventListener", "scrollY", "scrollTo"]
    .map((name) => [name, globalThis[name]]));
  globalThis.MutationObserver = class {
    constructor(callback) { this.callback = callback; observers.push(this); }
    observe() {}
    disconnect() {}
  };
  globalThis.window = {};
  globalThis.location = { hash: "#/search" };
  globalThis.history = {
    state: null,
    replaceState(state, _title, hash) {
      this.state = state;
      if (hash) globalThis.location.hash = hash;
    },
  };
  globalThis.addEventListener = () => {};
  globalThis.removeEventListener = () => {};
  globalThis.scrollY = 0;
  globalThis.scrollTo = () => {};
  document.body.replaceChildren(h("div", { id: "view" }));
  startRouter({ screens: [], head: () => [], changed: () => {} });
  let current = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    const path = String(url).split("?")[0];
    if (path === "/api/v1/search") return Response.json({
      items: current, filter: {}, titles: {}, notes: [], after: null, loading: false, empty: null,
      indexing: false, marker: "m1", preview: false, captured: true,
    });
    if (path === "/api/v1/search/count") return Response.json({ state: "exact", count: current.length });
    if (path === "/api/v1/search/arrivals") return Response.json({ state: "exact", count: 0 });
    throw new Error(`unexpected request ${url}`);
  });
  const packet = (key, at, type, freq, primary) => ({
    key, recording: "r".repeat(32), kind: "frame", encrypted: false,
    title: type, text: "", freq_hz: freq, channel_name: null, suggestion: null,
    seconds: null, checked: "none", unconfirmed: false, tags: [], matched: [],
    identities: [], t: at, snr_db: 12, type, primary_party: primary, raw_hash: null,
  });
  const describe = (body) => [...body.children].map((row) => {
    const classes = (row.getAttribute("class") || "").split(" ");
    if (classes.includes("search-group")) return `heading:${row.textContent}`;
    if (row.dataset?.burstGroup) {
      const keys = row.querySelectorAll("tr[data-key]").map((child) => child.getAttribute("data-key"));
      return `burst:${row.dataset.burstCount}:${keys.join("+")}`;
    }
    return `row:${row.getAttribute("data-key")}`;
  });
  const check = async (group, items) => {
    current = items;
    const stop = new AbortController();
    const grouped = groupedBy(group, stop.signal);
    const list = resultList({ address: parse("#/search"), signal: stop.signal }, {
      grid: grouped.grid, collapse: { enabled: () => true, windowSeconds: 5 },
    });
    document.body.replaceChildren(list.node);
    grouped.watch(list.node);
    await settle();
    const body = list.node.querySelector("tbody");
    observers.at(-1).callback([{ removedNodes: [], addedNodes: [...body.children] }]);
    const order = describe(body);
    stop.abort();
    list.pause();
    document.body.replaceChildren();
    await settle();
    return order;
  };
  const frequency = [
    packet("a1", "2025-01-01T00:00:10.500Z", "lora", 433_000_000, "lora::EX-A"),
    packet("a2", "2025-01-01T00:00:10.000Z", "lora", 433_000_000, "lora::EX-A"),
    packet("b1", "2025-01-01T00:00:08.000Z", "lora", 868_000_000, "lora::EX-B"),
    packet("a3", "2025-01-01T00:00:05.000Z", "lora", 433_000_000, "lora::EX-A"),
    packet("b2", "2025-01-01T00:00:02.500Z", "lora", 868_000_000, "lora::EX-B"),
    packet("b3", "2025-01-01T00:00:02.000Z", "lora", 868_000_000, "lora::EX-B"),
  ];
  const protocol = frequency.map((row) => row.key.startsWith("b")
    ? { ...row, type: "fsk", title: "fsk", primary_party: "fsk::EX-B" }
    : row);
  const burstsOnly = [
    packet("a1", "2025-01-01T00:00:10.500Z", "lora", 433_000_000, "lora::EX-A"),
    packet("a2", "2025-01-01T00:00:10.000Z", "lora", 433_000_000, "lora::EX-A"),
    packet("b1", "2025-01-01T00:00:08.000Z", "lora", 868_000_000, "lora::EX-B"),
    packet("b2", "2025-01-01T00:00:07.500Z", "lora", 868_000_000, "lora::EX-B"),
  ];
  try {
    assert.deepEqual(await check("frequency", frequency), [
      "heading:433.000 MHz · 3 loaded",
      "burst:2:a1+a2",
      "row:a3",
      "heading:868.000 MHz · 3 loaded",
      "row:b1",
      "burst:2:b2+b3",
    ]);
    assert.deepEqual(await check("protocol", protocol), [
      "heading:lora · 3 loaded",
      "burst:2:a1+a2",
      "row:a3",
      "heading:fsk · 3 loaded",
      "row:b1",
      "burst:2:b2+b3",
    ]);
    assert.deepEqual(await check("frequency", burstsOnly), [
      "heading:433.000 MHz · 2 loaded",
      "burst:2:a1+a2",
      "heading:868.000 MHz · 2 loaded",
      "burst:2:b1+b2",
    ]);
  } finally {
    if (PreviousObserver === undefined) delete globalThis.MutationObserver;
    else globalThis.MutationObserver = PreviousObserver;
    for (const [name, value] of Object.entries(previous)) {
      if (value === undefined) delete globalThis[name];
      else globalThis[name] = value;
    }
    document.body.replaceChildren();
  }
});

test("related sequence renders leading gaps once even when repeated or before an assembled position", async () => {
  const sequence = (await load("panel/sequence.js")).default;
  const render = (seq) => sequence.render(
    { key: "k1", rec: "r1" },
    { load: async () => ({ sequence: seq }) },
  );

  const matched = await render({
    field: "message_id",
    label: "Message ID",
    value: 77,
    position_label: "Part",
    window_seconds: 60,
    truncated: false,
    entries: [
      { key: "k1", recording: "r1", t: "2025-01-01T00:00:01Z", snr_db: 12, position: 1, current: true },
      { key: "k2", recording: "r2", t: "2025-01-01T00:00:02Z", snr_db: 14, position: 1, current: false },
    ],
    gaps: [{ after: null, before: 1, missing: [0] }],
  });
  const matchedItems = [...matched.querySelectorAll("li")].map((li) => li.textContent);
  assert.equal(matchedItems.filter((text) => text.includes("Missing part 0")).length, 1);
  assert.ok(matchedItems[0].includes("Missing part 0"));

  const assembled = await render({
    field: "message_reference_number",
    label: "Message reference",
    value: 91,
    position_label: "Block",
    window_seconds: 60,
    truncated: false,
    entries: [
      { key: "m1", recording: "r1", t: "2025-01-01T00:00:01Z", snr_db: 12, position: 2, current: true },
      { key: "m2", recording: "r2", t: "2025-01-01T00:00:02Z", snr_db: 14, position: 2, current: false },
    ],
    gaps: [{ after: null, before: 1, missing: [0] }],
  });
  const assembledItems = [...assembled.querySelectorAll("li")].map((li) => li.textContent);
  assert.equal(assembledItems.filter((text) => text.includes("Missing block 0")).length, 1);
  assert.ok(assembledItems[0].includes("Missing block 0"));
});

test("expanded bursts stay open across empty and non-empty search continuations", async (t) => {
  const { resultList } = await load("core/results.js");
  const { startRouter } = await load("core/router.js");
  const previous = Object.fromEntries(["window", "location", "history", "addEventListener", "removeEventListener", "scrollY", "scrollTo"]
    .map((name) => [name, globalThis[name]]));
  globalThis.window = {};
  globalThis.location = { hash: "#/search" };
  globalThis.history = {
    state: null,
    replaceState(state, _title, hash) {
      this.state = state;
      if (hash) globalThis.location.hash = hash;
    },
  };
  globalThis.addEventListener = () => {};
  globalThis.removeEventListener = () => {};
  globalThis.scrollY = 0;
  globalThis.scrollTo = () => {};
  document.body.replaceChildren(h("div", { id: "view" }));
  startRouter({ screens: [], head: () => [], changed: () => {} });

  const packet = (key, at, primary) => ({
    key, recording: "r".repeat(32), kind: "frame", encrypted: false,
    title: "LoRa", text: "", freq_hz: 433_000_000, channel_name: null, suggestion: null,
    seconds: null, checked: "none", unconfirmed: false, tags: [], matched: [],
    identities: [], t: at, snr_db: 12, type: "lora", primary_party: primary, raw_hash: null,
  });
  const reply = (items, after) => Response.json({
    items, filter: {}, titles: {}, notes: [], after, loading: false, empty: null,
    indexing: false, marker: "m1", preview: false, captured: true,
  });
  const gate = () => {
    let release;
    const wait = new Promise((resolve) => { release = resolve; });
    return { wait, release };
  };
  const page2Gate = gate();
  const page3Gate = gate();
  const pages = [
    async () => reply([
      packet("a1", "2025-01-01T00:00:10.500Z", "lora::EX-A"),
      packet("a2", "2025-01-01T00:00:10.000Z", "lora::EX-A"),
    ], "p2"),
    async () => { await page2Gate.wait; return reply([], "p3"); },
    async () => {
      await page3Gate.wait;
      return reply([
        packet("a3", "2025-01-01T00:00:09.500Z", "lora::EX-A"),
        packet("b1", "2025-01-01T00:00:02.500Z", "lora::EX-B"),
        packet("b2", "2025-01-01T00:00:02.000Z", "lora::EX-B"),
      ], "p4");
    },
    async () => reply([
      packet("c1", "2025-01-01T00:00:01.000Z", "lora::EX-C"),
      packet("c2", "2025-01-01T00:00:00.500Z", "lora::EX-C"),
    ], null),
  ];
  let pageIndex = 0;
  t.mock.method(globalThis, "fetch", async (url) => {
    const path = String(url).split("?")[0];
    if (path === "/api/v1/search") return pages[pageIndex++]();
    if (path === "/api/v1/search/count") return Response.json({ state: "exact", count: 7 });
    if (path === "/api/v1/search/arrivals") return Response.json({ state: "exact", count: 0 });
    throw new Error(`unexpected request ${url}`);
  });

  const stop = new AbortController();
  const list = resultList(
    { address: parse("#/search"), signal: stop.signal, place: { depth: 5, selected: [], lost: false, y: 0 } },
    { collapse: { enabled: () => true, windowSeconds: 5 } },
  );
  document.body.replaceChildren(list.node);
  try {
    await settle();
    const initialBursts = list.node.querySelectorAll("details.burst");
    assert.equal(initialBursts.length, 1);
    const firstDetails = initialBursts[0];
    firstDetails.open = true;
    firstDetails.querySelector("summary").focus();

    // Empty continuation page must keep the exact expanded <details> element and focus untouched.
    page2Gate.release();
    await settle();
    const afterEmpty = list.node.querySelectorAll("details.burst");
    assert.equal(afterEmpty.length, 1);
    assert.equal(afterEmpty[0], firstDetails);
    assert.equal(afterEmpty[0].open, true);
    assert.equal(document.activeElement, firstDetails.querySelector("summary"));

    // Non-empty continuation extending burst A and appending burst B must preserve burst A open and focus.
    page3Gate.release();
    await settle();
    const afterThird = list.node.querySelectorAll("details.burst");
    assert.equal(afterThird.length, 2);
    assert.equal(afterThird[0].open, true);
    assert.equal(afterThird[0].querySelectorAll("li[data-key]").length, 3);
    assert.equal(afterThird[1].open, false);
    assert.equal(document.activeElement, afterThird[0].querySelector("summary"));

    // Closing burst A and opening burst B persists across clicking Show more.
    afterThird[0].open = false;
    afterThird[1].open = true;
    const more = list.node.querySelectorAll("button").find((el) => el.textContent === "Show more");
    assert.ok(more, "Show more button is rendered once depth is reached");
    more.dispatchEvent(new Event("click"));
    await settle();
    const afterFourth = list.node.querySelectorAll("details.burst");
    assert.equal(afterFourth.length, 3);
    assert.equal(afterFourth[0].open, false);
    assert.equal(afterFourth[1].open, true);
    assert.equal(afterFourth[2].open, false);
  } finally {
    stop.abort();
    list.pause();
    for (const [name, value] of Object.entries(previous)) {
      if (value === undefined) delete globalThis[name];
      else globalThis[name] = value;
    }
    document.body.replaceChildren();
  }
});

test("compare with previous keeps receiver-only primary identities and rejects other senders", async (t) => {
  const { findPrevious } = await load("panel/summary.js");
  const found = {
    key: "a".repeat(64), recording: "b".repeat(32),
    identities: [{ id: "pocsag::EX-A", scheme: "pocsag", value: "EX-A", role: "receiver" }],
    heard: [
      { name: "t", value: "2025-01-01T00:00:20.000Z" },
      { name: "freq_hz", value: 153_350_000 },
    ],
    source: [{ name: "type", value: "pocsag" }],
  };
  const otherPager = { key: "c".repeat(64), recording: "d".repeat(32), primary_party: "pocsag::EX-B" };
  const otherSender = { key: "e".repeat(64), recording: "f".repeat(32), primary_party: "pocsag::EX-SENDER" };
  const earlierSame = { key: "1".repeat(64), recording: "2".repeat(32), primary_party: "pocsag::EX-A" };
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url) => {
    calls.push(url);
    return Response.json({ items: [otherPager, otherSender, earlierSame], after: null, complete: true });
  });
  const result = await findPrevious(found, new AbortController().signal);
  assert.deepEqual(result.item, earlierSame);
  const filter = JSON.parse(new URL(calls[0], "https://example.invalid").searchParams.get("filter"));
  assert.deepEqual(filter.identities, [{ id: "pocsag::EX-A" }]);
  assert.deepEqual(filter.roles, ["receiver"]);
  assert.equal(filter.frequencies, undefined);
});

test("packet diff includes extracted decoder check groups", async () => {
  const { compareItems } = await load("core/packet-diff.js");
  const base = {
    type: "pocsag",
    encrypted: false,
    heard: [{ name: "t", value: "2025-01-01T00:00:00.000Z" }, { name: "freq_hz", value: 153_350_000 }, { name: "snr_db", value: 14 }],
    fields: [],
    readings: [],
  };
  const a = {
    ...base,
    checks: {
      payload: [
        { name: "checked", label: "Payload check", value: "passed", says: "Passed" },
        { name: "crc", label: "CRC", value: "0x1234" },
      ],
      corrected: [{ name: "corrected_bits", label: "Corrected bits", value: 0 }],
      certainty: [{ name: "certainty", label: "Certainty", value: "decoded" }],
      other: [{ name: "alternatives", label: "Alternatives", parts: [{ name: "0", label: "0", value: "ALPHA" }] }],
    },
  };
  const b = {
    ...base,
    checks: {
      payload: [
        { name: "checked", label: "Payload check", value: "failed", says: "Failed" },
        { name: "crc", label: "CRC", value: "0x5678" },
      ],
      corrected: [{ name: "corrected_bits", label: "Corrected bits", value: 2 }],
      certainty: [{ name: "certainty", label: "Certainty", value: "decoded" }],
      other: [{ name: "alternatives", label: "Alternatives", parts: [{ name: "0", label: "0", value: "BRAVO" }] }],
    },
  };
  const diff = compareItems(a, b);
  const byName = Object.fromEntries(diff.fields.map((row) => [row.name, row]));
  assert.equal(byName["checks.corrected.corrected_bits"].status, "changed");
  assert.equal(byName["checks.corrected.corrected_bits"].delta, 2);
  assert.equal(byName["checks.payload.checked"].status, "changed");
  assert.equal(byName["checks.payload.crc"].status, "changed");
  assert.equal(byName["checks.certainty.certainty"].status, "same");
  assert.equal(byName["checks.other.alternatives.0"].status, "changed");
});
