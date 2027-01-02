// Only names chosen by the owner can appear without the qualification.
import { link } from "./address.js";
import { get } from "./api.js";
import { edit, inform } from "./dialog.js";
import { h } from "./dom.js";
import { askName, edited, editEvents, notice, put } from "./editing.js";
import { mhz } from "./format.js";
import { schemeName } from "./names.js";
import { anchor, button, field, note } from "./parts.js";
import { toast } from "./toast.js";

export const path = "/edits/suggestions";
export const possible = (name) => `Possibly ${name || "a withheld listing"}`;

// Keep in step with viewer/refresh/trunked.py SYSTEMS: one canonical protocol per system.
const SYSTEM_PROTOCOLS = {
  dmr: ["dmr", "dmr-lrrp", "dmr-tier3", "dmr-gps", "dmr-udt", "dmr-lip", "dmr-hytera", "dmr-locn"],
  dpmr: ["dpmr", "dpmr-data", "dpmr-radio"],
  nxdn: ["nxdn", "nxdn-data", "nxdn48", "nxdn96"],
  tetra: ["tetra", "tetra-data"],
  mpt: ["mpt", "mpt1327"],
  p25: ["p25", "p25p1", "p25p2", "p25-data", "p25-control"],
  edacs: ["edacs", "provoice"],
  smartnet: ["smartnet"],
};
const PROTOCOL_ALIASES = new Map();
const CANONICAL_PROTOCOL = new Map();
for (const protocols of Object.values(SYSTEM_PROTOCOLS)) {
  for (const protocol of protocols) {
    PROTOCOL_ALIASES.set(protocol, protocols);
    CANONICAL_PROTOCOL.set(protocol, protocols[0]);
  }
}
export const protocolAlias = (protocol) => CANONICAL_PROTOCOL.get(protocol) || protocol;
const protocolAliases = (protocol) => PROTOCOL_ALIASES.get(protocol) || (protocol ? [protocol] : []);
export const channelSubjects = (protocol, hz) => protocolAliases(protocol)
  .map((one) => `channel:${encodeURIComponent(one)}:${hz}`);

export function target(subject) {
  const [scheme, network, value] = subject.split(":").map(decodeURIComponent);
  if (scheme === "channel") return {
    label: `${mhz(value)} · ${protocolAlias(network)}`,
    href: link("search", { filters: { type: protocolAliases(network), freq: value, routine: "yes" } }),
  };
  return {
    label: [value, schemeName(scheme), network].filter(Boolean).join(" · "),
    href: link("identity", { filters: { id: subject } }),
  };
}

export const channelWho = (protocol, hz, name = null) => ({
  id: `channel:${encodeURIComponent(protocolAlias(protocol))}:${hz}`,
  scheme: "channel",
  value: String(hz),
  name,
});

/** Resolve the saved name before a guarded write so "was" is the value the store holds. */
export async function currentName(who, signal) {
  try {
    const { names = [] } = await get("/edits/names", {}, signal);
    return names.find((one) => one.id === who.id)?.name ?? null;
  } catch {
    return Object.hasOwn(who, "stored") ? who.stored : who.name ?? null;
  }
}

/** Open the explicit naming dialog from the target's current saved value. */
export async function adoptName(who, proposed, signal) {
  const name = await currentName(who, signal);
  if (signal?.aborted) return;
  askName({ ...who, name, stored: name }, proposed);
}

/** Ask the local register and offer a licence holder as a name, never as a fact. */
export function registerLookup({ hz, type, targets = [], signal, title = "Register lookup" }) {
  const result = h("div", { role: "status" }, "Checking the register…");
  const box = inform(title, result);
  const stop = new AbortController();
  box.addEventListener("close", () => stop.abort(), { once: true });
  const active = AbortSignal.any([signal, stop.signal].filter(Boolean));
  const query = type ? { hz, type } : { hz };
  get("/register", query, active).then(({ dated, possible_users: users, attribution }) => {
    if (active.aborted) return;
    result.replaceChildren(note(dated ? `Ofcom register dated ${dated}. A licence does not identify a signal.` : "No register available."));
    const chosen = targets.filter((one) => one.who?.id);
    if (users.length) {
      const list = users.map((row) => {
        const offers = chosen.map((one, i) => button(
          i === 0 ? "Use as name..." : `Use as ${one.label || "name"} name...`,
          async () => {
            const name = await currentName(one.who, active);
            if (active.aborted) return;
            box.close();
            askName({ ...one.who, name, stored: name }, row.name || "");
          },
          { cls: "link small" },
        ));
        return h("li", {}, `${row.name || "Organisation not published"} · ${row.licence} · ${mhz(row.hz)}`,
          offers.length > 0 && h("span", { class: "acts" }, ...offers));
      });
      result.append(h("ul", {}, list));
    } else if (dated) result.append(h("p", {}, "No matching licences."));
    if (attribution) result.append(h("p", { class: "small quiet" }, attribution));
  }).catch((error) => {
    if (!active.aborted) result.textContent = error.message;
  });
  return box;
}

function actions(one, candidate, signal) {
  const save = async (work) => {
    try {
      await work();
    } catch (error) {
      if (!signal?.aborted) toast(error.message);
    }
  };
  const accept = !candidate.context_only && button("Accept", () => save(async () => {
    notice(await put(`${path}/${candidate.id}`, { action: "accept" }));
    edited();
  }), { cls: "small" });
  const amend = !candidate.context_only && button("Edit", () => edit({
    title: `Name ${target(one.subject).label}`,
    body: field("Name", { name: "name", required: true, value: candidate.name || "", maxlength: 120 }),
    onSave: async ({ name }) => {
      const reply = await put(`${path}/${candidate.id}`, { action: "accept", value: name.trim() });
      notice(reply);
      edited();
    },
  }), { cls: "small" });
  const refuse = button("Refuse", () => save(async () => {
    await put(`${path}/${candidate.id}`, { action: "refuse" });
    toast("Refused. The same evidence will stay hidden.");
    edited();
  }), { cls: "small" });
  return h("span", { class: "acts" }, accept, amend, refuse);
}

/** Look up all the item's identities and its exact tuning in one request. */
export function beside(found, { signal } = {}) {
  const box = h("div", { class: "suggestions-inline" });
  const match = found.identities.map((who) => who.id);
  const protocol = found.source?.find((part) => part.name === "type")?.value;
  const hz = found.heard?.find((part) => part.name === "freq_hz")?.value;
  if (protocol && hz) match.push(...channelSubjects(protocol, hz));
  if (!match.length) return null;

  async function draw() {
    try {
      const reply = await get(path, { match }, signal);
      if (signal?.aborted) return;
      const rows = (reply.suggestions || []).filter((one) => !(one.name && !one.subject.startsWith("channel:")));
      const parts = [];
      for (const one of rows) {
        const label = target(one.subject).label;
        if (one.name) {
          parts.push(h("p", {}, h("span", { class: "quiet small" }, label, " · "), one.name));
          continue;
        }
        let candidate = null;
        if (reply.writable) {
          const detail = await get(path, { subject: one.subject }, signal);
          if (signal?.aborted) return;
          candidate = detail.suggestions?.[0]?.candidates?.[0] || null;
        }
        const name = candidate && !candidate.context_only && candidate.name ? candidate.name : one.possible;
        const line = h("p", {}, h("span", { class: "quiet small" }, label, " · "),
          anchor(possible(name), link("tags", { tab: "names", filters: { review: one.subject } }), { cls: "" }));
        if (reply.writable && candidate) line.append(" ", actions(one, candidate, signal));
        parts.push(line);
      }
      if (signal?.aborted) return;
      box.replaceChildren(...parts);
    } catch (error) {
      if (!signal?.aborted) box.replaceChildren(h("p", { class: "quiet" }, "Suggestions could not be checked. ", error.message));
    }
  }

  draw();
  editEvents.addEventListener("edited", draw, { signal });
  return box;
}
