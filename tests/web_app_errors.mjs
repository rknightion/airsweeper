// Run in Node, or load instead of app.js in a disposable copy of index.html.
const node = typeof document === "undefined";
const timer = globalThis.setTimeout;
const errors = [];
if (node) {
  // Only the DOM and canvas surface used by these routes; load the real page modules below.
  class Element extends EventTarget {
    children = [];
    attributes = new Map();
    style = {};
    value = "";
    width = 300;
    tagName;
    constructor(tag) { super(); this.tagName = tag.toUpperCase(); }
    append(...children) {
      this.children.push(...children);
      for (const child of children) if (child instanceof Element) child.parentElement = this;
    }
    replaceChildren(...children) { this.children = []; this.append(...children); }
    after(sibling) {
      const peers = this.parentElement.children;
      peers.splice(peers.indexOf(this) + 1, 0, sibling);
      sibling.parentElement = this.parentElement;
    }
    get textContent() { return this.children.map((c) => c instanceof Element ? c.textContent : c).join(""); }
    set textContent(text) { this.replaceChildren(text); }
    setAttribute(key, value) { this.attributes.set(key, value); }
    getAttribute(key) { return this.attributes.get(key); }
    querySelector() { return null; } // These routes have no conversation audio to pause.
    getContext() { return new Proxy({}, { get: () => () => {} }); }
    click() { this.dispatchEvent(new Event("click")); }
  }
  const events = new EventTarget(), ids = new Map();
  let hash = "";
  Object.assign(globalThis, {
    document: {
      createElement: (tag) => new Element(tag), querySelectorAll: () => [],
      getElementById(id) { if (!ids.has(id)) ids.set(id, new Element("div")); return ids.get(id); },
    },
    location: {
      get hash() { return hash; },
      set hash(value) { hash = value; queueMicrotask(() => events.dispatchEvent(new Event("hashchange"))); },
    },
    window: globalThis, addEventListener: events.addEventListener.bind(events),
    dispatchEvent: events.dispatchEvent.bind(events), scrollTo: () => {}, scrollY: 0,
    matchMedia: () => new EventTarget(), getComputedStyle: () => ({ getPropertyValue: () => "" }),
    Path2D: class { moveTo() {} lineTo() {} },
    ImageData: class { constructor(w, h) { this.data = new Uint8ClampedArray(w * h * 4); } },
    OffscreenCanvas: class { getContext() { return { putImageData() {} }; } },
    setTimeout: (...args) => timer(...args).unref(), // Do not keep Node open for status polling.
  });
  process.on("unhandledRejection", (error) => errors.push(error));
} else {
  addEventListener("unhandledrejection", (event) => errors.push(event.reason));
  addEventListener("error", (event) => errors.push(event.error || event.message));
}

const view = document.getElementById("view");
const descendants = (element) => Array.from(element.children).filter((child) => child.tagName)
  .flatMap((child) => [child, ...descendants(child)]);
const find = (tag, root = view) => descendants(root).find((child) => child.tagName === tag.toUpperCase());
const alerts = (root = view) => descendants(root).filter((child) => child.getAttribute("role") === "alert" && child.textContent.trim());
const sleep = (ms) => new Promise((resolve) => timer(resolve, ms));
function check(condition, message) { if (!condition) throw new Error(message); }
async function until(condition, message) {
  for (let n = 0; n < 200; n++) {
    if (condition()) return;
    await sleep(10);
  }
  check(false, message);
}

// Invented API replies only: no stored data, recordings, or external requests.
const centre_hz = 20_000_000, usable_hz = 1_000_000, radio = "test";
const start = "2020-01-01T00:00:00Z";
const slice = { centre_hz, usable_hz, radio };
const observation = {
  start, snr_db: 30, low_hz: centre_hz - 500, high_hz: centre_hz + 500, centre_hz,
  recording: 1, recording_name: "test", samples_kept: true, evidence: [], content: [],
};
const signal = {
  id: 1, centre_hz, width_hz: 1000, best_snr_db: 30, certainty: "unknown", visits: 1,
  first: start, last: start, also: [], found_by: [], named_by: [], neighbours: [], observations: [observation],
};
const one = { total: 1, signals: [signal] }, empty = { total: 0, signals: [] };
const picture = {
  low: centre_hz - 1000, high: centre_hz + 1000, seconds: 1,
  levels: "AAAAAA==", columns: 2, rows: 2, gaps: [],
};
const replies = {
  "api/status": { methods: { found: {}, named: {} }, signals: {}, recordings: {}, parts: [], synthetic: true },
  "api/slices": { slices: [slice] }, "api/detectors": { types: [] },
  "api/spectrum": { points: 2, radios: [{ radio, max_db: [25, 30], mean_db: [20, 25] }] },
  "api/signals/1": signal, "api/waterfall/1": picture, "api/quiet/1": { recordings: 1, faint: [] },
  "api/recordings": { recordings: [{ id: 1, ...slice, start, seconds: 1, clip: null, turned_off: [], errors: [] }] },
};
let nextSignals, nextCut, nextWaterfall;
const html = (status, body = "<h1>Proxy error</h1>") => new Response(body, { status, headers: { "Content-Type": "text/html" } });
globalThis.fetch = async (path) => {
  const [endpoint, query] = path.split("?");
  if (endpoint === "api/signals") {
    const next = nextSignals;
    nextSignals = null;
    return next ? await next : Response.json(new URLSearchParams(query).has("type") ? empty : one);
  }
  if (endpoint === "api/cut") return nextCut;
  if (endpoint === "api/waterfall/1" && new URLSearchParams(query).has("columns") && nextWaterfall) {
    const next = nextWaterfall;
    nextWaterfall = null;
    return await next;
  }
  check(Object.hasOwn(replies, endpoint), `Unexpected request: ${endpoint}`);
  return Response.json(replies[endpoint]);
};

async function exercise() {
  await import(node ? "../src/airsweeper/web/static/app.js" : "./app.js");
  const rowExists = () => Boolean(find("tbody")?.children.length);
  await until(rowExists, "Spectrum did not render its initial row");
  const filter = (value) => {
    const select = find("select");
    select.value = value;
    select.dispatchEvent(new Event("change"));
  };
  nextSignals = html(500);
  filter("unknown");
  await until(() => alerts().length === 1 && /\b500\b/.test(alerts()[0].textContent),
    "HTTP 500 filter failure must appear in one alert");
  const alert = alerts()[0];
  check(!/Proxy error|Unexpected token/i.test(alert.textContent), "Filter alert exposed the response body or parser error");
  filter("unknown");
  await until(() => !alerts().length && !find("tbody").children.length, "A successful filter must clear the alert and replace the rows");

  nextSignals = html(200, JSON.stringify(one));
  filter("");
  await until(() => alerts()[0] === alert, "A non-JSON content type must fail in the same alert even if the body parses");
  let finishFilter;
  nextSignals = new Promise((resolve) => { finishFilter = resolve; });
  filter("unknown");
  filter("");
  await until(() => !alerts().length && rowExists(), "The latest filter must succeed while an older request is pending");
  finishFilter(html(502));
  await sleep(0);
  check(!alerts().length && rowExists(), "A late filter failure must not replace the latest success");

  location.hash = "#/signal/1";
  const download = () => descendants(view).find((child) => child.tagName === "BUTTON" && child.textContent === "Download these samples");
  await until(download, "Signal did not render a download button");
  const button = download();
  nextCut = html(500);
  button.click();
  await until(() => alerts(button.parentElement).length === 1 && !button.disabled, "Failed cut did not restore its button and show an alert");
  const cutAlert = alerts(button.parentElement)[0];
  check(/\b500\b/.test(cutAlert.textContent) && !cutAlert.textContent.includes("Proxy error"), "Cut did not show the HTTP status instead of the body");
  const conflict = "another cut is being made; try again soon";
  nextCut = Response.json({ error: conflict }, { status: 409 });
  button.click();
  await until(() => !button.disabled, "Second cut did not restore its button");
  check(alerts(button.parentElement).length === 1 && alerts(button.parentElement)[0] === cutAlert && cutAlert.textContent.includes(conflict),
    "Two failed cuts must reuse one alert and preserve the JSON error message");
  nextCut = new Response("{", { status: 502, headers: { "Content-Type": "application/json" } });
  button.click();
  await until(() => !button.disabled, "Malformed cut error did not restore its button");
  check(/\b502\b/.test(cutAlert.textContent), "A malformed JSON error must fall back to the HTTP status");

  let finishWaterfall;
  nextWaterfall = new Promise((resolve) => { finishWaterfall = resolve; });
  location.hash = "#/recordings/1";
  await until(() => !nextWaterfall, "Recording did not request its waterfall");
  const oldChart = descendants(view).find((child) => child.className === "chart");
  check(oldChart?.textContent.includes("Loading the waterfall"), "Recording waterfall must show a loading line");
  location.hash = "#/";
  await until(() => find("h1")?.textContent === "Everything heard", "Spectrum did not render after leaving the recording");
  finishWaterfall(Response.json(picture));
  await sleep(0);
  const canvas = find("canvas");
  canvas.width = 3;
  dispatchEvent(new Event("resize"));
  await until(() => canvas.width > 3, "Late waterfall stole repaint from the current Spectrum chart");
  check(!find("canvas", oldChart), "Late waterfall painted into a detached view");
  location.hash = "#/recordings/1";
  await until(() => find("canvas")?.getAttribute("aria-label")?.startsWith("Waterfall"), "Current recording did not render its waterfall");
  check(errors.length === 0, `Uncaught page error: ${errors[0]}`);
}

try {
  await exercise();
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: "PASS" }));
  console.log("SPA error paths passed");
} catch (error) {
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: `FAIL: ${error.message}` }));
  throw error;
}
