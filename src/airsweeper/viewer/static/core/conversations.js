// Conversations as a list: what core/results.js needs to show one card for each of them.
import { playButton } from "../panel/conversation.js";
import { transcriptPill } from "../panel/shared/transcript-quality.js";
import { h } from "./dom.js";
import { count, mhz, seconds } from "./format.js";
import { badge, chip, partyChip, protectionBadge } from "./parts.js";
import { reasons } from "./results.js";
import { itemRow } from "./rows.js";
import { possible } from "./suggestions.js";
import { date, time } from "./time.js";

const calls = (n) => `${count(n)} ${n === 1 ? "call" : "calls"}`;
const called = (who) => (who?.name ? `${who.name} (${who.value})` : who?.value);
const display = (who) => who?.name || who?.value;
const isGroup = (who) => Boolean(who && String(who.scheme || "").endsWith("-group"));
const has = (value) => value !== null && value !== undefined;

function speakersTitle({ speakers, more_speakers: more }) {
  if (!speakers.length) return "Speaker not known";
  const all = speakers.map(called);
  if (more) return `${all.join(", ")} and ${count(more)} more`;
  return all.length > 1 ? `${all.slice(0, -1).join(", ")} and ${all.at(-1)}` : all[0];
}

/** The talkgroup, channel name or frequency leads a card, not its speaker list. */
function headline(row) {
  if (isGroup(row.to)) return called(row.to);
  if (row.channel_name) return row.channel_name;
  if (has(row.freq_hz)) return mhz(row.freq_hz);
  if (row.to) return called(row.to);
  if (row.title && row.type && row.title !== row.type) return row.title;
  return speakersTitle(row);
}

function speakerChips(row) {
  const chips = row.speakers.map((who) =>
    h("span", { class: "tag speaker-chip", "data-tip": who.id || undefined }, called(who)));
  if (row.more_speakers) {
    chips.push(h("span", { class: "tag speaker-chip", "data-tip": `${count(row.more_speakers)} more speakers` },
      `+${count(row.more_speakers)}`));
  }
  return chips;
}

function accessPills(row) {
  const labels = [];
  if (has(row.slot)) labels.push(`TS${row.slot}`);
  if (has(row.colour)) labels.push(`CC ${row.colour}`);
  if (has(row.ran)) labels.push(`RAN ${row.ran}`);
  if (has(row.nac)) labels.push(`NAC ${row.nac}`);
  if (row.network) labels.push(`Network ${row.network}`);
  return labels.map((label) => h("span", { class: "badge call-access" }, label));
}

function confidence(row) {
  const pill = transcriptPill(row.transcript, "Opening call");
  if (!pill) return null;
  return h("span", { class: "badge confidence-pill", title: pill.detail, "data-tip": pill.detail,
    "aria-label": pill.detail }, pill.label);
}

/** The text with the word that was found marked in it. The server counts whole characters. */
function marked({ text, at }) {
  if (!at) return text;
  const all = Array.from(text);
  const part = (...edges) => all.slice(...edges).join("");
  return [part(0, at[0]), h("mark", {}, part(...at)), part(at[1])];
}

const words = (label, text) => h("span", { class: "words" }, h("small", {}, label), text);
const members = (row) => row.members.map(({ key, recording }) => ({ key, rec: recording }));

/** filtered: something was searched for, so a card also says how many of its calls fit. */
export const conversations = (filtered) => ({
  path: "/calls/conversations",
  one: ["conversation", "conversations"],
  fresh: ["conversation with new calls", "conversations with new calls"],
  freeze: "/calls/conversations/freeze",
  title: headline,
  picks: members,
  picked: (n) => `, ${calls(n)}`,
  row(row, extra) {
    const item = { key: row.key, rec: row.recording };
    const { first_words: first, found } = row;
    const main = headline(row);
    const pill = !row.encrypted && confidence(row);
    const node = itemRow({
      item,
      cls: "conv",
      members: members(row),
      icon: row.encrypted ? "lock" : row.protection === "default_key" ? "key" : "call",
      title: main,
      sub: [
        !isGroup(row.to) && row.to && h("b", {}, called(row.to)),
        row.channel_name && main !== row.channel_name && h("span", { class: "channel-name" }, row.channel_name),
        has(row.freq_hz) && main !== mhz(row.freq_hz) && h("span", { class: "freq" }, mhz(row.freq_hz)),
        row.suggestion && h("span", { class: "tag suggestion" }, possible(row.suggestion.label)),
        row.title && row.title !== main && h("span", { class: "mode" }, row.title),
        ...speakerChips(row),
        ...accessPills(row),
        filtered && row.calls > 1 ? `${count(row.matching)} of ${calls(row.calls)} ${row.matching === 1 ? "matches" : "match"}` : calls(row.calls),
        row.seconds > 0 && seconds(row.seconds),
        protectionBadge(row.protection || (row.encrypted ? "encrypted" : "clear"), {
          headerOnly: row.header_only, keySource: row.key_source,
        }),
        !row.encrypted && row.some_encrypted && badge("Partly encrypted", { icon: "lock" }),
        ...row.tags.map((tag) => chip(tag)),
        ...reasons(row),
      ].filter(Boolean),
      more: [
        first && words("First words: ", found?.text === first ? marked(found) : first),
        found && found.text !== first && words("Found: ", marked(found)),
        pill,
      ].filter(Boolean),
      time: time(row.start),
      day: date(row.start),
      after: h("div", { class: "conv-acts" },
        row.to && partyChip(row.to, { role: "group", writable: Boolean(extra?.writable) }),
        row.sound && playButton(item, main.slice(0, 60))),
      ...extra,
    });
    // Grouping keys are identities; labels are only what the group header shows.
    node.dataset.groupTalkgroupId = isGroup(row.to) ? (row.to.id || called(row.to)) : "";
    node.dataset.groupTalkgroupLabel = isGroup(row.to) ? display(row.to) : "";
    node.dataset.groupChannel = has(row.freq_hz) ? String(row.freq_hz) : "";
    node.dataset.groupChannelLabel = row.channel_name || (has(row.freq_hz) ? mhz(row.freq_hz) : "Channel not recorded");
    return node;
  },
});
