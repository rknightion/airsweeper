// Drive the real signal page in Node. The Python caller replays the cut URLs
// against the real endpoint and checks the archives.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const signals = JSON.parse(readFileSync(0, "utf8"));
const requested = [], saved = [];
const timer = globalThis.setTimeout;

class Element extends EventTarget {
  attributes = new Map();
  children = [];
  value = "";
  disabled = false;
  constructor(tag) { super(); this.tagName = tag.toUpperCase(); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  get textContent() { return this.children.map((c) => c instanceof Element ? c.textContent : c).join(""); }
  set textContent(text) { this.children = [text]; }
  setAttribute(key, value) { this.attributes.set(key, String(value)); }
  querySelector() { return null; } // There is no conversation audio to pause.
  click() {
    if (this.disabled) return;
    if (this.tagName === "A") saved.push(this.attributes.get("download"));
    this.dispatchEvent(new Event("click"));
  }
}

const events = new EventTarget();
const ids = { view: new Element("main"), state: new Element("p"), notice: new Element("p") };
const location = { hash: `#/signal/${signals.wide.id}` };
Object.assign(globalThis, {
  document: { createElement: (tag) => new Element(tag), getElementById: (id) => ids[id], querySelectorAll: () => [] },
  location, addEventListener: events.addEventListener.bind(events), scrollTo: () => {},
  matchMedia: () => new EventTarget(),
  setTimeout: (...args) => timer(...args).unref(),
  fetch: async (path) => {
    const [endpoint] = path.split("?");
    if (endpoint === "api/status") return Response.json({ parts: [], synthetic: true, version: "test" });
    if (endpoint === "api/cut") {
      requested.push(`/${path}`);
      return new Response(new Blob(), { headers: { "Content-Type": "application/x-tar" } });
    }
    if (endpoint.startsWith("api/waterfall/")) return Response.json({ error: "No chart in this fixture" }, { status: 404 });
    const detail = Object.values(signals).find(({ id }) => endpoint === `api/signals/${id}`);
    assert.ok(detail, `Unexpected request: ${endpoint}`);
    return Response.json(detail);
  },
});

const descendants = (root) => root.children.filter((c) => c instanceof Element)
  .flatMap((c) => [c, ...descendants(c)]);
const find = (tag, text) => descendants(ids.view).find((c) => c.tagName === tag && c.textContent.startsWith(text));
const button = () => find("BUTTON", "Download these samples");
const query = () => new URLSearchParams(requested.at(-1)?.split("?")[1]);
const sleep = () => new Promise((resolve) => timer(resolve, 10));
async function until(condition, message) {
  for (let n = 0; n < 200; n++) {
    if (condition()) return;
    await sleep();
  }
  throw new Error(message);
}

await import("../src/airsweeper/web/static/app.js");
await until(button, "Wide signal did not render its download button");
button().click();
assert.ok(query().get("start") === "0" && query().has("seconds"), "Wide download did not send a default time range");
const defaultLength = Number(query().get("seconds"));
assert.ok(defaultLength > 32.55 && defaultLength < 32.56, "Wide download must use nearly the full cut allowance");
assert.ok(ids.view.textContent.includes("100 MB"), "Explain why the default was shortened");
await until(() => saved.length === 1 && button(), "Wide download did not save an archive");

const from = find("LABEL", "From (s)")?.children.find((c) => c.tagName === "INPUT");
const length = find("LABEL", "Length (s)")?.children.find((c) => c.tagName === "INPUT");
assert.equal(from?.attributes.get("type"), "number");
assert.equal(length?.attributes.get("type"), "number");
for (const [start, seconds] of [["", "1"], ["0", ""], ["not a number", "1"], ["0", "Infinity"],
  ["-1", "2"], ["0", "0"], ["0", "-1"], ["60", "1"], ["59.5", "1"], ["0", "40"]]) {
  [from.value, length.value] = [start, seconds];
  button().click();
  assert.equal(requested.length, 1, `Invalid interval ${start}, ${seconds} started a request`);
}
[from.value, length.value] = ["1.23456", "2.345672"];
button().click();
assert.equal(query().get("start"), "1.23456");
assert.equal(query().get("seconds"), "2.345672");
await until(() => saved.length === 2 && button(), "Selected slice did not save an archive");

const wideButton = button();
location.hash = `#/signal/${signals.narrow.id}`;
events.dispatchEvent(new Event("hashchange"));
await until(() => button() && button() !== wideButton, "Narrow signal did not render its download button");
button().click();
assert.equal(query().get("start"), "0");
assert.equal(Number(query().get("seconds")), signals.narrow.observations[0].seconds);
await until(() => saved.length === 3, "Narrow download did not save an archive");
assert.deepEqual(saved, ["wide_200000.tar", "wide_200000.tar", "narrow_201000.tar"]);
console.log(JSON.stringify(requested));
