// Run with Node, or load instead of app.js in a disposable index.html on loopback at 375 px.
const node = typeof document === "undefined";
const timer = globalThis.setTimeout;
const errors = [];

if (node) {
  // Replace browser primitives only. The browser uses the real layout and canvas.
  class Element extends EventTarget {
    children = [];
    attributes = new Map();
    style = {};
    value = "";
    clientWidth = 317;
    offsetWidth = 300;
    constructor(tag) { super(); this.tagName = tag.toUpperCase(); }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    get textContent() { return this.children.map((c) => c instanceof Element ? c.textContent : c).join(""); }
    set textContent(text) { this.replaceChildren(text); }
    setAttribute(key, value) { this.attributes.set(key, String(value)); }
    getAttribute(key) { return this.attributes.get(key) ?? null; }
    querySelectorAll(selector) {
      return this.children.flatMap((child) => {
        if (!(child instanceof Element)) return [];
        const match = selector.startsWith(".") ? child.className?.split(" ").includes(selector.slice(1)) : child.tagName === selector.toUpperCase();
        return [...(match ? [child] : []), ...child.querySelectorAll(selector)];
      });
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
    getBoundingClientRect() {
      const left = parseFloat(this.style.left) || 0;
      const width = this.className?.split(" ").includes("tip") ? this.offsetWidth : this.clientWidth;
      return { left, top: 0, width, right: left + width };
    }
    getContext() { return new Proxy({}, { get: () => () => {} }); }
    click() {
      if (this.disabled) return;
      this.dispatchEvent(new Event("click"));
      const href = this.getAttribute("href");
      if (href) location.hash = href;
    }
    focus() { document.activeElement = this; }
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
    PointerEvent: class extends Event {
      constructor(type, props) { super(type, props); Object.assign(this, { pointerId: props.pointerId, clientX: props.clientX, clientY: props.clientY }); }
    },
  });
  process.on("uncaughtException", (error) => errors.push(error.message));
  process.on("unhandledRejection", (error) => errors.push(String(error)));
} else {
  addEventListener("error", (event) => errors.push(event.message));
  addEventListener("unhandledrejection", (event) => errors.push(String(event.reason)));
}

globalThis.setTimeout = (fn, delay, ...args) => {
  if (delay !== 5000) return timer(fn, delay, ...args); // Keep polling out of the exercise.
};

// Generated display data only, not recordings or stored results. Honour the API's limit and offset.
const radio = "test", centre_hz = 20_000_000;
const type = { id: "fixture", kind: "signal", heard: 1, label: "A deliberately long label for an invented signal in a narrow spectrum chart" };
const signals = Array.from({ length: 5003 }, (_, i) => ({
  id: i + 1, centre_hz: i === 0 ? 19_015_000 : 19_800_000 + i * 100, width_hz: 100,
  type: i === 0 ? type : null, certainty: i === 0 ? "measured" : "unknown", best_snr_db: 10 + i, visits: 1, also: [],
}));
const replies = {
  "api/status": { methods: { found: { fixture: "a test method" }, named: { fixture: "a test method" } }, version: "test", signals: { unknown: 5002 }, recordings: {}, parts: [], synthetic: true },
  "api/slices": { slices: [{ radio, centre_hz, usable_hz: 2_000_000 }] }, "api/detectors": { types: [type] },
  "api/spectrum": { points: 2, radios: [{ radio, max_db: [25, 30], mean_db: [20, 25] }] },
  "api/groups": { groups: [], ungrouped: 5002 },
};
let signalRequests = 0, dropPage = false;
globalThis.fetch = async (path) => {
  const [endpoint, query] = path.split("?");
  if (endpoint === "api/signals") {
    signalRequests++;
    const q = new URLSearchParams(query);
    let rows = signals.filter((s) => (!q.get("low") || s.centre_hz >= Number(q.get("low"))) &&
      (!q.get("high") || s.centre_hz <= Number(q.get("high"))) &&
      (!q.get("type") || q.get("type") === (s.type?.id || "unknown")) &&
      (!q.get("certainty") || s.certainty === "measured") &&
      (!q.get("kind") || q.get("kind") === "signal") &&
      (!(q.get("found") || q.get("basis")) || s.type));
    if (q.get("sort") === "strength") rows = rows.toReversed();
    const offset = Number(q.get("offset")) || 0, limit = Number(q.get("limit")) || 500;
    if (limit > 5000) return Response.json({ error: "Limit must be at most 5000" }, { status: 400 });
    const page = dropPage && offset > 0 ? [] : rows.slice(offset, offset + limit);
    const reply = { total: rows.length, signals: page };
    if (q.get("prefix") === "1") {
      const ids = (end) => rows.slice(0, end).map((s) => s.id).join(",");
      reply.prefix = { before: ids(offset), through: ids(offset + page.length) };
    }
    return Response.json(reply);
  }
  if (!Object.hasOwn(replies, endpoint)) throw new Error(`Unexpected request: ${endpoint}`);
  return Response.json(replies[endpoint]);
};

const failures = [];
const expect = (condition, message) => { if (!condition) failures.push(message); };
const settle = () => new Promise((resolve) => timer(resolve, 0));
async function until(condition, message) {
  for (let n = 0; n < 200; n++) {
    if (condition()) return;
    await new Promise((resolve) => timer(resolve, 10));
  }
  throw new Error(message);
}

async function exercise() {
  if (!node) {
    history.replaceState(null, "", "#/");
    expect(innerWidth === 375, `Set the viewport to 375 px, not ${innerWidth} px`);
  }
  await import(node ? "../src/airsweeper/web/static/app.js" : "./app.js");
  const view = document.getElementById("view");
  const find = (selector) => view.querySelector(selector);
  const button = (title) => Array.from(view.querySelectorAll("button")).find((b) => b.textContent === title);
  const rows = () => Array.from(find("tbody")?.querySelectorAll("a") ?? [], (a) => a.getAttribute("href") ?? a.href);
  const visible = (element) => element && !element.hidden && (node || element.getBoundingClientRect().height > 0);
  const change = (input, value) => { input.value = value; input.dispatchEvent(new Event("change")); };
  await until(() => rows().length > 0, "Spectrum signal table did not render");
  const [low, high] = view.querySelectorAll("input");
  const chart = find(".chart"), canvas = find("canvas");
  // Synthetic events do not have native pointer capture. Deliver the whole gesture to its target.
  canvas.setPointerCapture = () => {};
  const pointer = (event, x, y) => {
    const box = canvas.getBoundingClientRect();
    canvas.dispatchEvent(new PointerEvent(event, { pointerId: 1, clientX: box.left + x, clientY: box.top + y }));
  };
  const tip = find(".tip");
  const { width, left, right } = chart.getBoundingClientRect();
  for (const [edge, x, y, content] of [["left", 37, 248, type.label], ["right", width - 3, 40, "over the noise"]]) {
    pointer("pointermove", x, y);
    const box = tip.getBoundingClientRect();
    expect(visible(tip) && tip.textContent.includes(content), `${edge}: missing spectrum tooltip`);
    expect(box.left >= left - 0.5 && box.right <= right + 0.5, `${edge}: spectrum tooltip leaves the chart`);
  }

  const setRange = async (field, value) => {
    const body = find("tbody");
    change(field, value);
    await until(() => find("tbody") !== body, "The signal table did not update for the range");
  };
  await setRange(low, "500");
  expect(/nothing recorded in this range/i.test(chart.textContent) && !visible(canvas), "Empty range does not explain that nothing was recorded");
  expect(!visible(tip), "An old tooltip stayed visible in an empty range");
  await setRange(high, "100");
  expect(/From is above To/i.test(chart.textContent) && !visible(canvas), "Inverted range does not explain that From is above To");
  expect(!/500\.00 to 100\.00/.test(find("h1").textContent), "The heading shows inverted bounds");
  const beforeDrag = signalRequests;
  pointer("pointerdown", 60, 50);
  pointer("pointermove", 120, 50);
  pointer("pointerup", 120, 50);
  await settle();
  expect(signalRequests === beforeDrag && !find(".select") && low.value === "500.000" && high.value === "100.000", "An empty chart accepted a drag");
  expect(errors.length === 0, `Spectrum raised a console error: ${errors.join("; ")}`);

  button("Show everything").click();
  await until(() => find("canvas") !== canvas && rows().length > 0, "Show everything did not restore the spectrum");
  const advance = async () => {
    const count = rows().length, body = find("tbody");
    button("Show more").click();
    await until(() => find("tbody") !== body || rows().length !== count || !button("Show more"), `Show more did not finish at ${count} signals`);
  };
  const toCap = async () => {
    for (let n = 0; n < 6 && rows().length < 5000 && button("Show more"); n++) await advance();
    if (rows().length !== 5000) throw new Error("Spectrum did not reach the 5000-row boundary");
  };
  signals.unshift({ ...signals[1], id: 5004, centre_hz: 19_010_000 });
  await advance();
  let prefix = rows();
  expect(prefix.length === 800 && prefix[0] === "#/signal/5004" && prefix.slice(1).every((link, i) => link === `#/signal/${i + 1}`), "Show more lost the new first signal below the cap");
  await toCap();
  signals.shift();
  await advance();
  prefix = rows();
  expect(prefix.length >= 5000 && prefix.every((link, i) => link === `#/signal/${i + 1}`), "Show more joined an old prefix to a shifted page after a removal");
  for (let n = 0; n < 2 && button("Show more"); n++) {
    const before = rows().length;
    await advance();
    if (rows().length <= before) {
      failures.push(`Show more stalled at ${before} signals`);
      break;
    }
  }
  const links = rows();
  expect(links.length === 5003 && links.every((link, i) => link === `#/signal/${i + 1}`), "Spectrum did not list all 5003 signals in order without repeats");
  expect(!button("Show more"), "Show more remained after the final page");

  const [from, to] = view.querySelectorAll("input");
  const [chooseType, kind, certainty, found, basis] = view.querySelectorAll("select");
  change(from, "20");
  change(to, "20.1");
  for (const [select, value] of [[chooseType, "fixture"], [kind, "artefact"], [certainty, "measured"], [found, "fixture"], [basis, "fixture"]]) change(select, value);
  const beforeSort = find("tbody");
  button("Strength (dB)").click();
  await until(() => find("tbody") !== beforeSort, "The table did not update for the prior filters");
  expect(rows().length === 0, "Prior Spectrum filters did not narrow the list");
  location.hash = "#/unknown";
  const listAll = () => Array.from(view.querySelectorAll("a")).find((a) => a.textContent === "List every unknown signal");
  await until(listAll, "Unknown view did not offer the all-unknown list");
  listAll().click();
  await until(() => find("tbody") && location.hash === "#/", "The all-unknown link did not open Spectrum");
  expect(rows().length > 0 && rows()[0] === "#/signal/5003", "List every unknown kept stale filters or lost the selected order");
  expect(/5002 signals/.test(view.textContent), "The all-unknown list did not include all 5002 unknown signals");
  await toCap();
  dropPage = true;
  await advance();
  expect(rows().length === 5000 && !button("Show more"), "An empty next page did not stop Show more without dropping existing rows");
}

try {
  await exercise();
  if (failures.length) throw new Error(failures.join("\n"));
  if (!node) document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: "PASS" }));
  console.log("Spectrum empty ranges, edge tooltips, paging through catalogue edits and all-unknown filters passed");
} catch (error) {
  if (node) {
    process.exitCode = 1;
    console.error(error);
  } else {
    document.body.append(Object.assign(document.createElement("pre"), { id: "web-check", textContent: `FAIL: ${error.message}` }));
    throw error;
  }
}
