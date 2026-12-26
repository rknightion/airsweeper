// Run in Node, or load instead of app.js in a disposable copy of index.html on loopback.
const node = typeof document === "undefined";
const timer = globalThis.setTimeout;

if (node) {
  // Only browser APIs are substituted; app.js and charts.js run unchanged.
  class Element extends EventTarget {
    children = [];
    attributes = new Map();
    style = {};
    className = "";
    value = "";
    clientWidth = 800;
    offsetWidth = 100;
    constructor(tag) { super(); this.tagName = tag.toUpperCase(); }
    append(...children) {
      for (const child of children) if (child instanceof Element) child.parentElement = this;
      this.children.push(...children);
    }
    replaceChildren(...children) {
      for (const child of this.children) if (child instanceof Element) child.parentElement = null;
      this.children = [];
      this.append(...children);
    }
    remove() {
      this.parentElement.children = this.parentElement.children.filter((child) => child !== this);
      this.parentElement = null;
    }
    get textContent() { return this.children.map((c) => c instanceof Element ? c.textContent : c).join(""); }
    set textContent(text) { this.replaceChildren(text); }
    setAttribute(key, value) { this.attributes.set(key, String(value)); }
    getAttribute(key) { return this.attributes.get(key) ?? null; }
    removeAttribute(key) { this.attributes.delete(key); }
    matches(selector) {
      const [, tag, attr] = /^([a-z][a-z0-9]*)(?:\[([a-z]+)\])?$/.exec(selector) || [];
      if (tag) return this.tagName === tag.toUpperCase() && (!attr || this.attributes.has(attr));
      return selector.startsWith(".") && this.className.split(" ").includes(selector.slice(1));
    }
    closest(selectors) {
      if (selectors.split(",").some((s) => this.matches(s.trim()))) return this;
      return this.parentElement?.closest(selectors) ?? null;
    }
    querySelector(selector) {
      for (const child of this.children) {
        if (!(child instanceof Element)) continue;
        const found = child.matches(selector) ? child : child.querySelector(selector);
        if (found) return found;
      }
      return null;
    }
    contains(child) { return child === this || Boolean(child?.parentElement && this.contains(child.parentElement)); }
    get isConnected() { return document.body.contains(this); }
    focus() { document.activeElement = this; }
    blur() { if (document.activeElement === this) document.activeElement = document.body; }
    click() { location.hash = this.getAttribute("href"); }
    getBoundingClientRect() { return { left: 0, top: 0 }; }
    getContext() { return new Proxy({}, { get: () => () => {} }); }
    setPointerCapture() {}
  }
  const events = new EventTarget(), body = new Element("body");
  const ids = { notice: new Element("p"), view: new Element("main"), state: new Element("p") };
  const links = ["#/", "#/recordings"].map((href) => {
    const link = new Element("a");
    link.setAttribute("href", href);
    return link;
  });
  body.append(...links, ...Object.values(ids));
  let hash = "#/";
  Object.assign(globalThis, {
    document: {
      body, title: "airsweeper", activeElement: body,
      createElement: (tag) => new Element(tag), getElementById: (id) => ids[id],
      querySelectorAll: () => links,
      querySelector: (selector) => links.find((a) => selector === `nav a[href="${a.getAttribute("href")}"]`),
    },
    location: {
      get hash() { return hash; },
      set hash(value) { hash = value; queueMicrotask(() => events.dispatchEvent(new Event("hashchange"))); },
    },
    window: globalThis, addEventListener: events.addEventListener.bind(events),
    scrollTo: () => {}, scrollY: 0,
    matchMedia: () => new EventTarget(), getComputedStyle: () => ({ getPropertyValue: () => "" }),
    Path2D: class { moveTo() {} lineTo() {} },
    PointerEvent: class extends Event { constructor(type, props) { super(type, props); Object.assign(this, { pointerId: props.pointerId, clientX: props.clientX, clientY: props.clientY }); } },
  });
}

// Generated display data only. No recordings, stored results, or API requests outside the fixture.
const radio = "test", centre_hz = 20_000_000;
const status = { methods: { found: {}, named: {} }, recordings: { done: 1 }, signals: {}, version: "test", parts: [], synthetic: true };
const slice = { radio, centre_hz, usable_hz: 1_000_000 };
const replies = {
  "api/status": status, "api/slices": { slices: [slice] }, "api/detectors": { types: [] },
  "api/recordings": { recordings: [] },
  "api/spectrum": { points: 2, radios: [{ radio, max_db: [25, 30], mean_db: [20, 25] }] },
};
let holdSlices, waitingForSlices = false;
globalThis.fetch = async (path) => {
  const endpoint = path.split("?")[0];
  if (endpoint === "api/slices" && holdSlices) {
    waitingForSlices = true;
    await holdSlices;
  }
  if (endpoint === "api/signals") {
    const visits = status.recordings.done;
    return Response.json({ total: 1, signals: [{ id: 1, centre_hz, width_hz: 1000, best_snr_db: 30, certainty: "unknown", visits, also: [] }] });
  }
  check(Object.hasOwn(replies, endpoint), `Unexpected request: ${endpoint}`);
  return Response.json(replies[endpoint]);
};
let nextPulse;
globalThis.setTimeout = (fn, delay, ...args) => {
  if (delay === 5000) { nextPulse = fn; return; }
  return timer(fn, delay, ...args);
};
const sleep = (ms) => new Promise((resolve) => timer(resolve, ms));
function check(condition, message) { if (!condition) throw new Error(message); }
async function until(condition, message) {
  for (let n = 0; n < 200; n++) {
    if (condition()) return;
    await sleep(10);
  }
  check(false, message);
}

async function exercise() {
  if (!node) history.replaceState(null, "", "#/");
  await import(node ? "../src/airsweeper/web/static/app.js" : "./app.js");
  const view = document.getElementById("view");
  const find = (selector) => view.querySelector(selector);
  const canvas = () => find("canvas");
  const visits = (n) => Array.from(find("tbody")?.querySelector("tr")?.children ?? []).some((td) => td.textContent === `${n}x`);
  const rendered = () => until(() => visits(status.recordings.done), "The idle poll did not show the new data");
  const pulse = async (changed = false) => {
    if (changed) status.recordings.done++;
    await nextPulse();
    await sleep(0); // Settle DOM work driven by the immediate fixture responses.
  };
  await until(() => visits(1) && nextPulse, "Spectrum did not show the initial signal");

  for (const [name, target] of [
    ["a sort button", () => find("th").querySelector("button")],
    ["a table link", () => find("tbody").querySelector("a")],
    ["an overview link", () => find(".tiles").querySelector("a")],
    ["a frequency field", () => find("input")],
  ]) {
    const focused = target(), original = canvas();
    focused.focus({ preventScroll: true });
    check(document.activeElement === focused, `Could not focus ${name}`);
    if (focused.tagName === "INPUT") focused.value = "19.8";
    await pulse(true);
    check(canvas() === original, `Polling rebuilt Spectrum while ${name} had focus`);
    check(document.activeElement === focused, `Polling stole focus from ${name}`);
    if (focused.tagName === "INPUT") check(focused.value === "19.8", "Polling cleared an uncommitted frequency");
    focused.blur();
    await pulse();
    await rendered();
  }

  const original = canvas(), chart = find(".chart");
  // Dispatch synthetic pointer input even in the browser. A synthetic pointer cannot be captured.
  // Explicitly deliver move/up to the canvas, as native capture does during a drag.
  original.setPointerCapture = () => {};
  const { left, top } = original.getBoundingClientRect();
  const pointer = (target, type, x) => {
    const bubbles = type !== "pointerenter" && type !== "pointerleave";
    const event = () => new PointerEvent(type, { pointerId: 1, pointerType: "mouse", clientX: left + x, clientY: top + 50, bubbles });
    target.dispatchEvent(event());
    if (node && target === original && bubbles) chart.dispatchEvent(event()); // EventTarget has no DOM tree.
  };
  pointer(chart, "pointerenter", 100);
  pointer(original, "pointermove", 100);
  const tip = find(".tip"), reading = tip.textContent;
  check(!tip.hidden && reading, "The chart did not show a tooltip");
  await pulse(true);
  check(canvas() === original && tip.isConnected && !tip.hidden && tip.textContent === reading, "Polling removed the chart tooltip");

  pointer(original, "pointerdown", 100);
  pointer(original, "pointermove", 200);
  const selection = find(".select");
  check(selection?.isConnected, "The drag did not draw a selection");
  pointer(chart, "pointerleave", 200);
  await pulse(true);
  check(canvas() === original && selection.isConnected, "Polling removed a held chart selection");
  pointer(original, "pointerup", 200);
  await until(() => find("input").value !== "" && !selection.isConnected, "The held drag did not apply its frequency range");
  await pulse();
  await until(() => canvas() !== original && visits(status.recordings.done), "The idle poll did not refresh after the drag");

  // Focus can arrive after the poll has started fetching the replacement view.
  let releaseSlices;
  holdSlices = new Promise((resolve) => { releaseSlices = resolve; });
  const pending = pulse(true), link = find("tbody").querySelector("a");
  await until(() => waitingForSlices, "The poll did not fetch replacement data");
  link.focus({ preventScroll: true });
  releaseSlices();
  await pending;
  holdSlices = null;
  check(link.isConnected && document.activeElement === link, "An in-flight poll replaced newly focused content");
  link.blur();
  await pulse();
  await rendered();

  for (const path of ["#/recordings", "#/"]) {
    const nav = document.querySelector(`nav a[href="${path}"]`);
    nav.focus({ preventScroll: true });
    nav.click();
    await until(() => find("h1") === document.activeElement && Boolean(canvas()) === (path === "#/"), `Navigation to ${path} did not focus the new heading`);
  }
  await pulse(true);
  await rendered();
}

try {
  await exercise();
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: "PASS" }));
  console.log("Spectrum polling preserved active inspection and refreshed when idle");
} catch (error) {
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: `FAIL: ${error.message}` }));
  throw error;
}
