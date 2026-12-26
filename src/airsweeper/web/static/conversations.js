import { mhz } from "./charts.js";

const date = (utc) => new Date(utc).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
const time = (utc) => utc.slice(11, 19);
const title = (part) => part.group != null ? `Talk group ${part.group}` : `${mhz(part.hz)} MHz`;
const unique = (items) => [...new Set(items.filter(Boolean))];
const speakerName = (part) => {
  if (!part.speaker) return "Unknown speaker";
  return part.saved_speaker ? part.speaker.replace(/^speaker (?=\d+$)/i, "Speaker ") : `Radio ID ${part.speaker}`;
};

export function conversations(view, el, get, current) {
  let request = 0;
  let pollTimer, appliedFilters;
  const words = el("input", { name: "words", type: "search", placeholder: "Search transcripts and messages" });
  const controls = el("form", { class: "panel controls call-filters", role: "search", autocomplete: "off" },
    el("label", { class: "phrase" }, "Words", words),
    ...[
      ["from", "From (UTC)", "datetime-local"], ["to", "Until (UTC)", "datetime-local"],
      ["low", "Low (MHz)", "number"], ["high", "High (MHz)", "number"],
      ["type", "Type", "text", "DMR, AM…"], ["group", "Talk group"], ["radio", "Radio ID"],
    ].map(([name, caption, type = "text", placeholder]) => el("label", {}, caption,
      el("input", { name, type, placeholder, step: type === "number" ? "any" : null, min: type === "number" ? "0" : null }))),
    el("button", { type: "submit", class: "primary" }, "Search"),
    el("button", { type: "reset" }, "Clear"));
  const toggle = el("button", { type: "button", class: "toggle-filters", "aria-expanded": "false", onclick() {
    const expanded = controls.classList.toggle("expanded");
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.textContent = expanded ? "Hide filters" : "More filters";
  } }, "More filters");
  controls.querySelector(".phrase").after(toggle);
  const include = el("input", { type: "checkbox", onchange: () => load() });
  const summary = el("span", {});
  const info = el("div", { class: "feed-info" }, summary,
    el("label", {}, include, " Show calls under 0.7 s or near silence"));
  const announcement = el("span", { role: "status" });
  const refresh = el("button", { type: "button", hidden: true, onclick: () => load(0, appliedFilters) }, "Refresh results");
  const update = el("div", {}, announcement, refresh);
  const saved = history.state?.calls;
  if (saved) {
    for (const [name, value] of Object.entries(saved.fields)) controls.elements.namedItem(name).value = value;
    include.checked = saved.all;
    if (Object.entries(saved.fields).some(([k,v]) => k !== "words" && v)) toggle.click();
  }
  const count = el("p", { class: "quiet", role: "status" });
  const list = el("div", { class: "call-list" });
  const detail = el("section", { class: "panel call-detail", "aria-label": "Selected conversation" });
  const heading = el("div", { class: "call-heading" }, el("h1", {}, "Conversations"), count);
  const layout = el("div", { class: "call-layout" }, list, detail);
  view.replaceChildren(heading);

  function select(item, button, clicked, all, shared) {
    detail.querySelector("audio")?.pause();
    for (const other of list.querySelectorAll(".call-row")) other.removeAttribute("aria-current");
    button.setAttribute("aria-current", "true");
    const parts = item.parts.filter((p) => !p.copy);
    const first = parts[0];
    const speakers = unique(parts.filter((p) => p.speaker).map(speakerName));
    const channels = unique(parts.map((p) => mhz(p.hz)));
    const src = `api/conversations/${encodeURIComponent(item.id)}.mp3?all=${all ? 1 : 0}`;
    const originalSrc = src + "&original=1";
    const cleaned = parts.some(p => p.cleaned);
    // An open shared page without the version switch must keep playing originals.
    const audio = el("audio", { controls: true, preload: "none", src: shared && !cleaned ? originalSrc : src,
      "aria-label": "Play conversation", onerror() {
        player.replaceChildren(el("p", { role: "alert" }, "Could not play audio. The server may be busy or a clip unavailable."),
          el("button", { onclick() {
            player.replaceChildren(audio);
            audio.load();
            audio.play().catch(() => {}); // The native controls remain available if autoplay is blocked.
          } }, "Retry audio"));
      } });
    const player = el("div", {}, audio);
    const version = cleaned && el("button", { onclick() {
      const original = audio.src.includes("original=1");
      audio.src = original ? src : originalSrc;
      this.textContent = original ? "Play original" : "Play cleaned version";
      player.replaceChildren(audio);
      audio.play().catch(() => {});
    } }, "Play original");
    const meta = [first.mode.toUpperCase(), first.group != null && channels.join(", ") + " MHz", first.slot != null && `Slot ${first.slot}`].filter(Boolean);
    const transcript = parts.map((p) => {
      const who = speakerName(p);
      return el("li", {}, el("time", { dateTime: p.utc }, time(p.utc)),
        el("div", {}, el("div", { class: "speaker" }, el("i", { class: "dot " + (speakers.indexOf(who) % 2 === 0 ? "named" : "") }),
          el("strong", {}, who),
          channels.length > 1 && el("span", { class: "quiet" }, `${mhz(p.hz)} MHz`)),
        el("small", { class: "quiet" }, [p.seconds != null && `${p.seconds.toFixed(2)} s`, p.cleaned && "Cleaned audio"].filter(Boolean).join(" · ")),
        ...(p.encrypted ? "Encrypted · no audio" : p.transcript || "No transcript").split("\n").map((line) => el("p", { class: p.transcript ? "" : "quiet" }, line))));
    });
    const message = (m) => el("li", {}, el("div", { class: "speaker" },
      el("time", { dateTime: m.utc }, time(m.utc)), el("strong", {}, m.mode.toUpperCase())), el("p", {}, m.text));
    const notes = item.messages.map(message);
    detail.replaceChildren(el("div", { class: "call-heading" }, el("h2", {}, title(first)), el("span", { class: "quiet" }, meta.join(" · "))),
      el("p", { class: "quiet" }, `${date(item.start)} · ${time(item.start)} – ${date(item.end) !== date(item.start) ? date(item.end) + " " : ""}${time(item.end)} UTC`),
      parts.some((p) => p.playable) ? player : el("p", { class: "quiet" }, parts.every(p => p.encrypted) ? "Encrypted · no audio" : "No playable audio"), ...(version ? [version] : []),
      el("div", { class: "call-body" },
        el("section", {}, el("h3", {}, "Transcript"), el("ol", {}, transcript)),
        el("section", {}, el("h3", {}, "Messages"),
          item.message_match && el("div", {}, el("h4", {}, "Matching message outside the first 100"), el("ol", {}, message(item.message_match))),
          notes.length ? el("ol", {}, notes) : el("p", { class: "quiet" }, "No messages during these calls."),
          item.more_messages && el("p", { class: "quiet" }, "Showing the first 100 messages."))),
      el("footer", { class: "quiet" }, `${parts.length} transmission${parts.length === 1 ? "" : "s"} · ${item.uncertain ? "Estimated match" : "Matched"} by ${item.reason}`,
        item.parts.length > parts.length && ` · ${item.parts.length - parts.length} duplicate receptions omitted`));
    if (clicked && matchMedia("(max-width: 760px)").matches) detail.scrollIntoView({ block: "start" });
  }

  function showFeed(feed) {
    const recordings = feed.waiting == null ? `${feed.recordings} recordings` :
      `${feed.recordings} recordings published · ${feed.waiting} waiting from the last accepted list`;
    const text = `${recordings} · ${(feed.hours || 0).toFixed(2)} hours of radio · Published ${date(feed.refreshed)} at ${time(feed.refreshed)} UTC${feed.transcripts ? "" : " · No transcripts yet"}`;
    if (summary.textContent !== text) summary.textContent = text;
  }

  function showUpdate(changed) {
    if (refresh.hidden === !changed) return;
    announcement.textContent = changed ? "New conversation results are available. " : "";
    refresh.hidden = !changed;
  }

  function watchFeed(token, shown) {
    const active = () => current() && token === request;
    async function poll() {
      if (!active()) return;
      try {
        if (document.hidden) return;
        const { feed } = await get("conversations/status");
        if (!active() || !feed) return;
        const changed = shown.revision && feed.revision ? shown.revision !== feed.revision :
          shown.recordings !== feed.recordings;
        showUpdate(changed);
        if (!changed) {
          shown = { ...shown, ...feed };
          showFeed(shown);
        }
      } catch {
        // An older server or a temporary read failure need not disturb listening.
      } finally {
        if (active()) pollTimer = setTimeout(poll, 5000);
      }
    }
    pollTimer = setTimeout(poll, 5000);
  }

  async function load(offset = 0, filters = { fields: Object.fromEntries(new FormData(controls)), all: include.checked }) {
    const token = ++request;
    clearTimeout(pollTimer);
    const { fields, all } = filters;
    const query = { ...fields, all: all ? "1" : "" };
    for (const k of ["low", "high"]) if (query[k]) query[k] = String(Math.round(Number(query[k]) * 1e6));
    count.textContent = "Searching…";
    try {
      const { items, more, feed, shared } = await get("conversations", { ...query, offset });
      if (!current() || token !== request) return;
      appliedFilters = filters;
      history.replaceState({ ...history.state, calls: { fields, all, offset } }, "");
      if (feed) {
        showFeed(feed);
        showUpdate(false);
        words.placeholder = feed.transcripts ? "Search transcripts and messages" : "Search messages";
        watchFeed(token, feed);
      }
      view.replaceChildren(heading, ...(feed ? [info, update] : []), controls, layout);
      count.textContent = items.length ? `${offset + 1}–${offset + items.length} · Newest first` : "No matches";
      detail.hidden = !items.length;
      detail.querySelector("audio")?.pause();
      detail.replaceChildren();
      list.replaceChildren();
      if (!items.length) {
        list.append(Object.values(query).some(Boolean)
          ? el("section", {}, el("p", {}, "No conversations match these filters."),
            el("button", { onclick: () => controls.reset() }, "Clear filters"))
          : el("p", {}, "No conversations to show yet."));
        return;
      }
      const rows = items.map((item) => {
        const parts = item.parts.filter((p) => !p.copy);
        const first = parts[0];
        const excerpt = parts.find((p) => p.transcript);
        const preview = excerpt?.saved_speaker ? `${speakerName(excerpt)} · ${excerpt.transcript}` :
          excerpt?.transcript || item.messages[0]?.text || (parts.every(p => p.encrypted) ? "Encrypted · no audio" : `${parts.reduce((n,p) => n + (p.seconds || 0), 0).toFixed(1)} s · ${speakerName(first)}`);
        const row = el("button", { class: "call-row", onclick: () => select(item, row, true, all, shared) },
          el("span", { class: "call-heading" }, el("strong", {}, title(first)), el("span", { class: "mode" }, first.mode.toUpperCase())),
          el("span", { class: "quiet" }, `${date(item.start)} · ${time(item.start)} UTC · ${parts.length} part${parts.length === 1 ? "" : "s"}`),
          el("span", { class: "preview" }, preview));
        return row;
      });
      list.append(el("div", { class: "panel" }, rows),
        el("div", { class: "call-heading" },
          offset > 0 && el("button", { onclick: () => load(Math.max(0, offset - 12)) }, "Newer"),
          more && el("button", { onclick: () => load(offset + items.length) }, "Older")));
      select(items[0], rows[0], false, all, shared);
    } catch (error) {
      if (!current() || token !== request) return;
      list.replaceChildren();
      detail.hidden = true;
      detail.querySelector("audio")?.pause();
      detail.replaceChildren();
      count.textContent = "";
      if (error.status === 404) {
        view.replaceChildren(heading, el("section", { class: "panel" },
          el("h2", {}, "Conversations are not set up"),
          el("p", {}, "Connect a private call store to search and play recorded calls."),
          el("details", {}, el("summary", {}, "Set up the call store"),
            el("p", {}, "Set conversation_database or conversation_dsn_file under [web] in config.toml and restart the server.")),
          el("a", { href: "#/" }, "Back to Spectrum")));
      } else if (error.status === 400) {
        view.replaceChildren(heading, controls, el("p", { role: "alert" }, error.message));
      } else {
        view.replaceChildren(heading, el("section", { class: "panel", role: "alert" },
          el("p", {}, "The call store is unavailable."),
          el("button", { onclick: () => load(offset) }, "Retry")));
      }
    }
  }
  controls.addEventListener("submit", (e) => { e.preventDefault(); load(); });
  controls.addEventListener("reset", () => { include.checked = false; setTimeout(() => load(), 0); });
  return load(saved?.offset);
}
