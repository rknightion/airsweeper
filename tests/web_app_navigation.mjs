// Run in Node, or load instead of app.js in a disposable copy of index.html.
const node = typeof document === "undefined";
const timer = globalThis.setTimeout;
const mutations = [];

if (node) {
  // Minimal DOM for the Spectrum and Recordings routes. The browser runs the same flow on the real shell.
  class Element extends EventTarget {
    children = [];
    attributes = new Map();
    style = {};
    value = "";
    constructor(tag) { super(); this.tagName = tag.toUpperCase(); }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    get textContent() { return this.children.map((c) => c instanceof Element ? c.textContent : c).join(""); }
    set textContent(text) {
      this.replaceChildren(text);
      if (this === notice) mutations.push(text);
    }
    setAttribute(key, value) { this.attributes.set(key, String(value)); }
    getAttribute(key) { return this.attributes.get(key) ?? null; }
    removeAttribute(key) { this.attributes.delete(key); }
    querySelector(tag) {
      for (const child of this.children) {
        if (!(child instanceof Element)) continue;
        const found = child.tagName === tag.toUpperCase() ? child : child.querySelector(tag);
        if (found) return found;
      }
      return null;
    }
    closest() { return null; } // The refresh in this check is triggered with focus on a nav link.
    focus() { document.activeElement = this; }
    getContext() { return new Proxy({}, { get: () => () => {} }); }
  }
  const events = new EventTarget(), notice = new Element("p"), body = new Element("body");
  const ids = { notice, view: new Element("main"), state: new Element("p") };
  const links = ["#/", "#/recordings"].map((href) => {
    const a = new Element("a");
    a.setAttribute("href", href);
    a.click = () => { location.hash = href; };
    return a;
  });
  let hash = "#/";
  Object.assign(globalThis, {
    document: {
      body, title: "airsweeper", activeElement: body,
      createElement: (tag) => new Element(tag), querySelectorAll: () => links,
      getElementById: (id) => ids[id],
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
  });
}

const notice = document.getElementById("notice");
const region = node ? null : notice.closest('[role="status"]');
if (!node) new MutationObserver((records) => mutations.push(...records)).observe(notice, { childList: true, characterData: true, subtree: true });
let nextPulse;
globalThis.setTimeout = (fn, delay, ...args) => {
  if (delay === 5000) { nextPulse = fn; return; }
  return timer(fn, delay, ...args);
};

// Invented API metadata and plot levels, not recordings or stored results.
const radio = "test";
const slice = { centre_hz: 20_000_000, usable_hz: 1_000_000, radio };
const status = { methods: { found: {}, named: {} }, version: "test", signals: {}, recordings: {}, parts: [], synthetic: true };
const replies = {
  "api/status": status, "api/slices": { slices: [slice] }, "api/detectors": { types: [] },
  "api/signals": { total: 0, signals: [] }, "api/recordings": { recordings: [] },
  "api/spectrum": { points: 2, radios: [{ radio, max_db: [25, 30], mean_db: [20, 25] }] },
};
globalThis.fetch = async (path) => {
  const endpoint = path.split("?")[0];
  if (!Object.hasOwn(replies, endpoint)) throw new Error(`Unexpected request: ${endpoint}`);
  return Response.json(replies[endpoint]);
};

function check(condition, message) { if (!condition) throw new Error(message); }
async function until(condition, message) {
  for (let attempt = 0; attempt < 200; attempt++) {
    if (condition()) return;
    await new Promise((resolve) => timer(resolve, 10));
  }
  check(false, message);
}

async function exercise() {
  if (!node) history.replaceState(null, "", "#/");
  await import(node ? "../src/airsweeper/web/static/app.js" : "./app.js");
  const view = document.getElementById("view");
  const heading = () => view.querySelector("h1");
  await until(() => heading()?.textContent === "Everything heard" && nextPulse, "Spectrum did not render");
  check(document.title === "Everything heard - airsweeper", "Initial Spectrum title does not name the view");
  check(document.activeElement === document.body, "First render moved focus");

  const link = (path) => document.querySelector(`nav a[href="${path}"]`);
  const navigate = async (path, name) => {
    link(path).focus();
    link(path).click();
    await until(() => heading()?.textContent === name && document.activeElement === heading(), `Navigation did not focus ${name}`);
    check(heading().getAttribute("tabindex") === "-1", "Focused heading must stay out of the Tab order");
    check(document.title === `${name} - airsweeper`, `Navigation did not set the title for ${name}`);
  };
  await navigate("#/recordings", "Recordings");
  await navigate("#/", "Everything heard");
  const low = view.querySelector("input");
  low.value = "20";
  low.dispatchEvent(new Event("change"));
  await until(() => heading()?.textContent === "20.00 to 20.50 MHz", "Frequency range did not change");
  check(document.title === "20.00 to 20.50 MHz - airsweeper", "The zoomed title must show the selected range");

  if (!node) check(region?.closest("aside, main, header"), "Notice must have a status region inside a landmark");
  check(notice.textContent.includes("These signals are invented"), "Synthetic notice was not shown");
  const first = heading(), unchanged = mutations.length;
  link("#/").focus();
  status.recordings = { done: 1 };
  await nextPulse();
  await until(() => heading() !== first && heading()?.textContent === "20.00 to 20.50 MHz", "New data did not refresh the overview");
  check(document.activeElement === link("#/"), "Background refresh moved focus to the view");
  check(mutations.length === unchanged, "Unchanged notice text was rewritten during polling");

  Object.assign(status, { synthetic: false, country: "generic", countries: ["generic", "example"] });
  await nextPulse();
  check(notice.textContent.startsWith("No country is chosen"), "Changed status did not replace the notice text");
  check(mutations.length === unchanged + 1, "Changed notice text should be written once");
  status.countries = ["generic"];
  await nextPulse();
  check(notice.textContent === "" && mutations.length === unchanged + 2, "Expired notice should be cleared once");
  if (!node) check(region.isConnected && !region.hidden, "The status region must persist when empty");
}

try {
  await exercise();
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: "PASS" }));
  console.log("SPA navigation and status passed");
} catch (error) {
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: `FAIL: ${error.message}` }));
  throw error;
}
