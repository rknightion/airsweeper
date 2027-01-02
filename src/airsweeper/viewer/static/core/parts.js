// Small shared parts. Each returns an element.
import { link } from "./address.js";
import { h } from "./dom.js";
import { askName } from "./editing.js";
import { icon } from "./icons.js";
import { roleName } from "./names.js";

/**
 * cls: main, small, link, tiny, pill, icon or danger. name: a fixed name for this control, so that
 * the focus can return to it when its label changes, such as from "Name it" to "Rename".
 */
export const button = (label, run, { cls = "", name, icon: picture, aria, pressed, disabled, tip, id } = {}) =>
  h("button", {
    type: "button", class: `btn ${cls}`.trim(), id, disabled, "data-name": name || aria || label, "data-tip": tip,
    "aria-label": aria, "aria-pressed": pressed === undefined ? undefined : String(Boolean(pressed)), on: run && { click: run },
  }, picture && icon(picture), label && h("span", {}, label));

export const anchor = (label, href, { cls = "btn", icon: picture, aria } = {}) =>
  h("a", { class: cls || undefined, href, "aria-label": aria, "data-name": aria || label }, picture && icon(picture), h("span", {}, label));

/** Show the searchable id and, if escaped in it, the decoder's exact kind too. */
export const exactIdentity = (id, scheme) => h("span", {}, h("code", {}, id),
  !id.startsWith(`${scheme}:`) && [" (", h("code", {}, scheme), ")"]);

export const head = (title, sub, right) =>
  h("div", { class: "head" },
    h("div", {}, h("h1", { tabindex: "-1" }, title), sub && h("p", { class: "quiet" }, sub)),
    right && h("div", { class: "head-r" }, right));

/** list holds [label, href, current]. */
export const tabs = (label, list) =>
  h("nav", { class: "tabs", "aria-label": label },
    list.map(([text, href, current]) => h("a", { href, "aria-current": current && "page" }, text)));

/** Buttons that belong together, where one is chosen. list holds [value, label]. */
export const choice = (label, list, value, run) =>
  h("div", { class: "seg", role: "group", "aria-label": label },
    list.map(([v, text]) => button(text, () => run(v), { pressed: v === value })));

/** A labelled input. options: [value, label] pairs for a list to choose from. rows: a text area. */
export function field(label, { name, value = "", options, rows, hint, on, ...rest }) {
  let input;
  if (options) {
    input = h("select", { name, on, ...rest },
      options.map(([v, text]) => h("option", { value: v, selected: String(v) === String(value) }, text)));
  } else if (rows) input = h("textarea", { name, rows, on, ...rest }, value);
  else input = h("input", { name, value, autocomplete: "off", on, ...rest });
  return h("label", { class: "fld" }, h("span", {}, label), input, hint && h("small", {}, hint));
}

let errorNumber = 0;

/** Link the current error to its controls without replacing their other descriptions. */
export function fieldErrors(problem) {
  const existing = problem.getAttribute("id");
  const id = existing || `field-error-${++errorNumber}`;
  if (!existing) problem.setAttribute("id", id);
  // Expose the alert before the form mounts. Only its empty box stays out of layout.
  problem.classList.add("live-empty");
  problem.hidden = false;
  const descriptions = (input) => input.getAttribute("aria-describedby")?.match(/\S+/g) || [];
  let fields = [];
  function clear() {
    for (const input of fields) {
      const keep = descriptions(input).filter((part) => part !== id);
      if (keep.length) input.setAttribute("aria-describedby", keep.join(" "));
      else input.removeAttribute("aria-describedby");
      input.removeAttribute("aria-invalid");
    }
    fields = [];
    problem.textContent = "";
  }
  return {
    clear,
    edited: ({ target }) => { if (fields.includes(target)) clear(); },
    show(text, ...inputs) {
      clear();
      fields = inputs;
      for (const input of fields) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", [...descriptions(input), id].join(" "));
      }
      problem.textContent = text;
    },
  };
}

/** A validation error for the named controls of a form, not a general save or network failure. */
export class FieldError extends Error {
  constructor(message, ...names) {
    super(message);
    this.fields = names;
  }
}

export const check = (label, { name, checked, count, on, ...rest }) =>
  h("label", { class: "ck" }, h("input", { type: "checkbox", name, checked, on, ...rest }),
    h("span", {}, label), count !== undefined && h("b", {}, count));

/** A tag. auto: added by a rule. remove: a function that takes it off. */
export const chip = (label, { auto, remove, href } = {}) =>
  h("span", { class: auto ? "tag auto" : "tag", "data-tip": auto && "Added by a rule" },
    href ? h("a", { href }, label) : label,
    remove && button("", remove, { cls: "tiny", icon: "x", aria: `Remove ${label}` }));

export const badge = (label, { icon: picture, tone = "", tip } = {}) =>
  h("span", { class: `badge ${tone}`.trim(), "data-tip": tip }, picture && icon(picture), label);

/** The tier names shared with the service and the export columns. */
export const PROTECTION_LABELS = {
  __proto__: null, clear: "Clear", default_key: "Default key", obfuscated: "De-whitened",
  scrambled: "Scrambled", access_restricted: "Access restricted", encrypted: "Encrypted",
};

/** A badge for one protection tier. Clear stays implicit in lists and shows in the detail drawer. */
export function protectionBadge(tier, { headerOnly = false, keySource, detail = false } = {}) {
  if (!tier) return null;
  if (tier === "clear" && !detail) return null;
  const source = keySource && `${keySource === "published" ? "Published" : "Default"} key (${keySource})`;
  if (tier === "clear") return badge(PROTECTION_LABELS.clear, { tone: "subtle" });
  if (tier === "default_key") {
    return badge(PROTECTION_LABELS.default_key, {
      icon: "key", tone: "info", tip: source || "Factory-default or published key",
    });
  }
  if (tier === "obfuscated") {
    return badge(PROTECTION_LABELS.obfuscated, {
      icon: "unlock", tone: "open", tip: "De-whitened or de-obfuscated; open over the air",
    });
  }
  if (tier === "scrambled") {
    return badge(PROTECTION_LABELS.scrambled, {
      icon: "unlock", tone: "open", tip: "Weak voice scrambler; open over the air",
    });
  }
  if (tier === "access_restricted") {
    return badge(PROTECTION_LABELS.access_restricted, {
      icon: "warn", tone: "caution", tip: "Access-restricted signalling (RAS)",
    });
  }
  return badge(headerOnly ? "Encrypted · headers only" : PROTECTION_LABELS.encrypted, {
    icon: "lock", tone: "locked",
    tip: headerOnly ? "Encrypted body withheld; clear outer headers kept" : "Encrypted; payload withheld",
  });
}

export const CHECKS = {
  __proto__: null, // the state comes from the server
  passed: () => badge("Check passed", { icon: "check", tone: "good" }),
  failed: () => badge("Check failed", { icon: "warn", tone: "bad" }),
  none: () => badge("No check"),
};

/** Names and values. An empty value is left out. */
export const facts = (list) =>
  h("dl", {}, list.filter(([, v]) => v !== undefined && v !== null && v !== "")
    .map(([name, value]) => h("div", {}, h("dt", {}, name), h("dd", {}, value))));

export const note = (...children) => h("div", { class: "note-box" }, children);


function partyParts(who) {
  if (who.scheme) return { scheme: who.scheme, network: who.network || "", value: who.value || "" };
  try {
    const parts = String(who.id || "").split(":").map(decodeURIComponent);
    if (parts.length === 3 && parts[0] && parts[2]) return { scheme: parts[0], network: parts[1], value: parts[2] };
  } catch {
    // Fall back to the stored fields below.
  }
  return { scheme: who.scheme || "", network: who.network || "", value: who.value || who.id || "" };
}

/**
 * A shared identity chip: [Role badge] Name (ID), or ID when unnamed. It links to the identity
 * and offers inline Name/Rename when writable. plain keeps it non-interactive inside a row button.
 */
export function partyChip(who, { role, writable = false, onNamed, plain = false, href, labelClass } = {}) {
  if (!who) return null;
  const parts = partyParts(who);
  const id = who.id || `${encodeURIComponent(parts.scheme)}:${encodeURIComponent(parts.network)}:${encodeURIComponent(parts.value)}`;
  const info = { ...who, ...parts, id };
  const label = info.name ? `${info.name} (${info.value})` : info.value;
  const name = plain
    ? h("span", { class: labelClass ? `party-name ${labelClass}` : "party-name" }, label)
    : anchor(label, href || link("identity", { filters: { id } }), { cls: labelClass || "" });
  return h("span", { class: "party-chip", "data-party": id },
    role && badge(roleName(role, parts.scheme)),
    name,
    writable && !plain && button(info.name ? "Rename" : "Name", onNamed || (() => askName(info)),
      { cls: "link small", name: `name ${id}`, aria: `${info.name ? "Rename" : "Name"} ${label}` }));
}
