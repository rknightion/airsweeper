// Run with Node, or load instead of app.js in a disposable copy of index.html on loopback.
const node = typeof document === "undefined";
const timer = globalThis.setTimeout;

if (node) {
  // Substitute browser primitives only. The router and Spectrum are the real modules.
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
    querySelector(selector) {
      return descendants(this).find((c) => selector.startsWith(".")
        ? c.className?.split(" ").includes(selector.slice(1)) : c.tagName === selector.toUpperCase());
    }
    getBoundingClientRect() { return { left: 0, top: 0 }; }
    getContext() { return new Proxy({}, { get: () => () => {} }); }
    focus() {}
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
    PointerEvent: class extends Event { constructor(type, props) { super(type); Object.assign(this, props); } },
  });
  globalThis.setTimeout = (...args) => timer(...args).unref();
}

// Invented API display data, not recordings or stored results. Keep marks apart and narrow.
const radio = "test", centre_hz = 20_000_000, usable_hz = 1_000_000;
const examples = [
  [0.15, "signal", "Fixture transmission", /named signal/i],
  [0.35, null, "Unknown", /unknown/i],
  [0.60, "interference", "Fixture carrier", /interference/i],
  [1, "artefact", "Fixture image", /receiver artefact/i],
];
const signals = examples.map(([fraction, kind, label], i) => ({
  id: i + 1, centre_hz: centre_hz + (fraction - 0.5) * usable_hz,
  width_hz: 100, best_snr_db: 20, visits: 1, also: [],
  type: kind && { id: `example-${i}`, label, kind, heard: 1 }, certainty: kind ? "measured" : "unknown",
}));
const stamp = "2000-01-01T00:00:00Z";
const replies = {
  "api/status": { methods: { found: {}, named: {} }, signals: { measured: 3, unknown: 1 }, recordings: { done: 1 },
    used_bytes: 0, free_bytes: 0, version: "test", parts: [], synthetic: true },
  "api/slices": { slices: [{ radio, centre_hz, usable_hz }] },
  "api/detectors": { types: signals.flatMap((s) => s.type || []) },
  "api/spectrum": { points: 5, radios: [{ radio, max_db: [8, 20, 10, 15, 10], mean_db: [5, 15, 7, 10, 7] }] },
  "api/signals": { total: signals.length, signals },
  "api/signals/4": { ...signals[3], first: stamp, last: stamp, found_by: [], named_by: [], neighbours: signals.slice(0, 3),
    observations: [{ recording: 1, recording_name: "Fixture recording", start: stamp, snr_db: 20, certainty: "measured",
      low_hz: 20_499_950, high_hz: 20_500_050, duty: 1, bursts: 1, examined: true, evidence: [], content: [] }] },
};
globalThis.fetch = async (path) => {
  const [endpoint] = path.split("?");
  if (endpoint === "api/waterfall/1") return Response.json({ error: "No samples in this fixture" }, { status: 404 });
  if (!Object.hasOwn(replies, endpoint)) throw new Error(`Unexpected request: ${endpoint}`);
  return Response.json(replies[endpoint]);
};

const descendants = (root) => Array.from(root.children).filter((c) => typeof c !== "string")
  .flatMap((c) => [c, ...descendants(c)]);
const names = (root) => descendants(root).filter((c) => c.getAttribute("role") === "img")
  .map((c) => c.getAttribute("aria-label") || "");

async function until(condition, message) {
  for (let n = 0; n < 200; n++) {
    const found = condition();
    if (found) return found;
    await new Promise((resolve) => timer(resolve, 10));
  }
  throw new Error(message);
}

async function exercise() {
  const view = document.getElementById("view");
  const failures = [];
  const expect = (ok, message) => { if (!ok) failures.push(message); };
  const body = await until(() => view.querySelector("tbody"), "Spectrum did not render the fixture rows");
  const canvas = view.querySelector("canvas"), tip = view.querySelector(".tip");
  const box = canvas.getBoundingClientRect();
  const rows = Array.from(body.children);
  for (const [fraction, , label, category] of examples) {
    const row = rows.find((r) => r.textContent.includes(label));
    expect(row && names(row).some((name) => category.test(name)), `Spectrum row for ${label} has no accessible category`);
    const x = Math.min(canvas.clientWidth - 6, 34 + fraction * (canvas.clientWidth - 38));
    canvas.dispatchEvent(new PointerEvent("pointermove", { clientX: box.left + x, clientY: box.top + 248 }));
    expect(!tip.hidden && tip.textContent.includes(label) && category.test(tip.textContent),
      `Spectrum tooltip for ${label} has no category`);
  }
  canvas.dispatchEvent(new PointerEvent("pointerleave"));
  location.hash = "#/signal/4";
  const heading = await until(() => {
    const h1 = view.querySelector("h1");
    return h1?.textContent.includes("Fixture image") && h1;
  }, "Receiver artefact detail did not open");
  expect(names(heading).some((name) => examples[3][3].test(name)), "Signal detail heading has no accessible category");
  const nearby = view.querySelector("tbody");
  for (const [, , label, category] of examples.slice(0, 3)) {
    const row = Array.from(nearby.children).find((r) => r.textContent.includes(label));
    expect(row && names(row).some((name) => category.test(name)), `Close by row for ${label} has no accessible category`);
  }
  if (failures.length) throw new Error(failures.join("\n"));
}

try {
  const inspect = !node && new URLSearchParams(location.search).has("inspect");
  if (!node && !inspect) history.replaceState(null, "", "#/");
  await import(node ? "../src/airsweeper/web/static/app.js" : "./app.js");
  if (!inspect) {
    await exercise();
    if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: "PASS" }));
    console.log("Signal categories are named in Spectrum, its tooltips and signal detail");
  }
} catch (error) {
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: `FAIL: ${error.message}` }));
  throw error;
}
