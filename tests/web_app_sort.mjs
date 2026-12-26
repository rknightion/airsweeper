// Run in Node, or load instead of app.js in a disposable copy of index.html on loopback.
const node = typeof document === "undefined";
const timer = globalThis.setTimeout;

if (node) {
  // Substitute browser APIs only; run the real router, table and chart modules.
  class Element extends EventTarget {
    children = [];
    attributes = new Map();
    style = {};
    clientWidth = 800;
    constructor(tag) { super(); this.tagName = tag.toUpperCase(); }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    get textContent() { return this.children.map((c) => c instanceof Element ? c.textContent : c).join(""); }
    set textContent(text) { this.replaceChildren(text); }
    setAttribute(key, value) { this.attributes.set(key, String(value)); }
    getAttribute(key) { return this.attributes.get(key) ?? null; }
    querySelector(tag) {
      for (const child of this.children) {
        if (!(child instanceof Element)) continue;
        const found = child.tagName === tag.toUpperCase() ? child : child.querySelector(tag);
        if (found) return found;
      }
      return null;
    }
    click() { this.dispatchEvent(new Event("click")); }
    focus() {}
    getContext() { return new Proxy({}, { get: () => () => {} }); }
  }
  const events = new EventTarget();
  const ids = { notice: new Element("p"), view: new Element("main"), state: new Element("p") };
  let hash = "#/";
  Object.assign(globalThis, {
    document: { createElement: (tag) => new Element(tag), getElementById: (id) => ids[id], querySelectorAll: () => [] },
    location: {
      get hash() { return hash; },
      set hash(value) { hash = value; queueMicrotask(() => events.dispatchEvent(new Event("hashchange"))); },
    },
    window: globalThis, addEventListener: events.addEventListener.bind(events), scrollTo: () => {},
    matchMedia: () => new EventTarget(), getComputedStyle: () => ({ getPropertyValue: () => "" }),
    Path2D: class { moveTo() {} lineTo() {} },
  });
}

// Invented API display data, not recordings or stored results.
const radio = "test", centre_hz = 20_000_000;
const slice = { radio, centre_hz, usable_hz: 1_000_000 };
const signals = [
  { id: 1, centre_hz, width_hz: 1000, best_snr_db: 10, certainty: "unknown", visits: 1, also: [] },
  { id: 2, centre_hz: centre_hz + 10_000, width_hz: 2000, best_snr_db: 30, certainty: "measured", visits: 2, also: [] },
];
const replies = {
  "api/status": { methods: { found: {}, named: {} }, recordings: {}, signals: {}, version: "test", parts: [], synthetic: true },
  "api/slices": { slices: [slice] }, "api/detectors": { types: [] }, "api/groups": { groups: [] },
  "api/spectrum": { points: 2, radios: [{ radio, max_db: [25, 30], mean_db: [20, 25] }] },
  "api/recordings": { recordings: [{ ...slice, id: 1, start: "2000-01-01T00:00:00Z", seconds: 1, gain: null,
    dropped: null, clip: null, state: "done", turned_off: [], errors: [], format: "test", bytes: 0 }] },
  "api/quiet/1": { recordings: 1, verdict: "quiet", faint: [] },
};
let lastSort;
globalThis.fetch = async (path) => {
  const [endpoint, query] = path.split("?");
  if (endpoint === "api/signals") {
    lastSort = new URLSearchParams(query).get("sort");
    const rows = lastSort && lastSort !== "frequency" ? signals.toReversed() : signals;
    return Response.json({ total: rows.length, signals: rows });
  }
  if (endpoint === "api/waterfall/1") return Response.json({ error: "The samples were removed." }, { status: 404 });
  if (!Object.hasOwn(replies, endpoint)) throw new Error(`Unexpected request: ${endpoint}`);
  return Response.json(replies[endpoint]);
};
globalThis.setTimeout = (fn, delay, ...args) => {
  if (delay !== 5000) return timer(fn, delay, ...args); // Polling is not part of this check.
};

async function until(condition, message) {
  for (let n = 0; n < 200; n++) {
    if (condition()) return;
    await new Promise((resolve) => timer(resolve, 10));
  }
  throw new Error(message);
}

async function exercise() {
  if (!node) history.replaceState(null, "", "#/");
  await import(node ? "../src/airsweeper/web/static/app.js" : "./app.js");
  const view = document.getElementById("view");
  const head = () => view.querySelector("thead");
  const headers = () => Array.from(head().querySelector("tr").children);
  const columns = [
    ["Frequency (MHz)", "frequency", "ascending"], ["Certainty", "certainty", "descending"],
    ["Width", "width", "descending"], ["Strength (dB)", "strength", "descending"], ["Heard", "visits", "descending"],
  ];
  const failures = [];
  const expect = (condition, message) => { if (!condition) failures.push(message); };
  const checkSort = (label, key, direction) => {
    const active = headers().filter((th) => th.getAttribute("aria-sort") !== null);
    const actual = active[0]?.getAttribute("aria-sort");
    expect(active.length === 1 && active[0].textContent === label && actual === direction,
      `${label}: expected sole aria-sort=${direction}, got ${actual}`);
    expect(lastSort === key, `${label}: expected sort request ${key}, got ${lastSort}`);
    const first = view.querySelector("tbody").querySelector("a").getAttribute("href");
    expect(first === `#/signal/${direction === "ascending" ? 1 : 2}`, `${label}: unexpected first signal after sort`);
    if (!node) {
      const mark = active[0]?.querySelector('button [aria-hidden="true"]');
      const style = mark && getComputedStyle(mark, "::after");
      const arrow = direction === "ascending" ? "↑" : "↓";
      expect(style?.content === `"${arrow}"` && style.visibility === "visible" && mark.getBoundingClientRect().width > 0,
        `${label}: missing visible ${arrow} arrow`);
    }
  };
  await until(head, "Spectrum did not render its signal table");
  checkSort(...columns[0]);
  for (const column of [...columns.slice(1), columns[0]]) {
    const [label] = column;
    const button = headers().find((th) => th.textContent === label)?.querySelector("button");
    if (!button) throw new Error(`Spectrum has no ${label} sort button`);
    const before = head();
    button.click();
    await until(() => head() && head() !== before, `${label}: activating sort did not refresh the table`);
    checkSort(...column);
  }

  for (const route of ["#/unknown/1", "#/recordings/1"]) {
    const before = head();
    location.hash = route;
    await until(() => head() && head() !== before, `${route}: signal table did not render`);
    expect(!head().querySelector("button"), `${route}: unexpected button in thead`);
    expect(headers().some((th) => th.textContent === "Frequency (MHz)"), `${route}: missing frequency heading`);
    expect(headers().every((th) => th.getAttribute("aria-sort") === null), `${route}: unexpected aria-sort`);
  }
  if (failures.length) throw new Error(failures.join("\n"));
}

try {
  await exercise();
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: "PASS" }));
  console.log("Spectrum sorting and plain detail headers passed");
} catch (error) {
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: `FAIL: ${error.message}` }));
  throw error;
}
