// The edit controls share the same history and job endpoints, including all three ways to undo.
import { link } from "./address.js";
import { get, send } from "./api.js";
import { edit } from "./dialog.js";
import { h } from "./dom.js";
import { watchChanges } from "./events.js";
import { count } from "./format.js";
import { schemeName } from "./names.js";
import { button, field } from "./parts.js";
import { go } from "./router.js";
import { toast } from "./toast.js";

export const editEvents = new EventTarget();
// Broadcast an invalidation, never the edited text or the target identity.
let changes;
const invalidate = () => editEvents.dispatchEvent(new Event("edited"));
export function startEditSync() {
  if (changes || typeof BroadcastChannel !== "function") return;
  changes = new BroadcastChannel("viewer-edits");
  changes.onmessage = invalidate;
}
export function edited() {
  invalidate();
  changes?.postMessage("edited");
}
const changePath = (id) => `/changes/${id}`;
export const historyLink = (id) => link("tags", { tab: "history", filters: { change: id } });
export const put = (path, body) => send("POST", path, body);
export const publicItem = ({ key, rec, recording }) => ({ key, recording: recording || rec || "" });
export const itemLink = ({ key, recording, kind, type }) => kind === "signal" || type === "signal"
  ? link("workbench", { filters: { recording, key } })
  : link("search", { item: { key, rec: recording } });

/** Watch the worker without reissuing the edit if the connection fails. */
export async function finish(reply, status) {
  if (!reply.job) return reply;
  const path = `/jobs/${reply.job}`;
  const cancel = button("Stop job", async () => {
    cancel.disabled = true;
    try { await put(`${path}/cancel`); } catch (error) { toast(error.message); cancel.disabled = false; }
  }, { cls: "small" });
  const by = Date.now() + 120_000;
  try {
    do {
      // Subscribe before reading: even ready during the GET means the reply may be stale.
      let stop, deadline;
      const changed = new Promise((wake) => {
        stop = watchChanges("job", wake, 350);
        deadline = setTimeout(wake, by - Date.now());
      });
      try {
        const job = await get(path);
        const active = ["waiting", "running"].includes(job.state);
        status?.replaceChildren(`${count(job.progress)} of ${count(job.total)} checked`, ...(active ? [" ", cancel] : []));
        if (!active) return { ...await get(changePath(reply.id)), jobState: job.state, error: job.error };
        await changed;
      } finally {
        stop();
        clearTimeout(deadline);
      }
    } while (Date.now() < by);
    throw new Error("The job is still running.");
  } catch (error) {
    // The write was accepted. The status request failing does not mean the change failed.
    return { id: reply.id, watchError: error.message };
  }
}

let turning = false;

export function notice(reply, action = "save") {
  if (reply.watchError) {
    toast(reply.watchError, { label: "See History", run: () => go(historyLink(reply.id)) });
    return;
  }
  const { counts, summary } = reply;
  const failed = counts.failed ? `; ${count(counts.failed)} failed` : "";
  const held = counts.held ? `; ${count(counts.held)} left alone` : "";
  const since = reply.attempts.at(-1);
  const said = action === "redo" && since ? `${count(since.changed)} redone` : summary;
  const stopped = reply.jobState === "cancelled" ? "; job stopped" : reply.error ? `; ${reply.error}` : "";
  toast(`${said}${failed}${held}${stopped}.`, [
    counts.done > 0 && action !== "undo" && { label: "Undo", run: () => turn(reply.id, "undo") },
    (failed || held || stopped) && { label: "See History", run: () => go(historyLink(reply.id)) },
  ]);
}

export async function apply(body, status) {
  const reply = await finish(await put("/changes", body), status);
  notice(reply);
  edited();
  return reply;
}

export async function turn(id, action, status) {
  if (turning) return;
  turning = true;
  try {
    const made = await put(`${id ? changePath(id) : "/changes"}/${action}`);
    if (made.id === null) { toast("There is nothing to undo."); return; }
    const reply = await finish(made, status);
    notice(reply, action);
    edited();
    return reply;
  } catch (error) {
    toast(error.message);
  } finally {
    turning = false;
  }
}

export function askName(who, proposed) {
  const scope = who.network ? `Scoped to network ${who.network}.` : "Applies to this identity across networks (unscoped).";
  // Keep the exact stored value for the optimistic check, separate from a display fallback.
  const stored = Object.hasOwn(who, "stored") ? who.stored : who.name;
  edit({
    title: `Name ${who.value} on ${schemeName(who.scheme)}`,
    body: [
      field("Name", { name: "name", value: proposed ?? who.name ?? "", maxlength: 120, hint: "Leave blank to remove the name." }),
      h("p", { class: "quiet small" }, scope, " ", h("code", {}, who.id)),
    ],
    onSave: ({ name }) => apply({ kind: "name", subject: who.id, value: name.trim() || null, was: stored ?? null }),
  });
}

export function saveSearch({ filters, sort }) {
  edit({
    title: "Save this search",
    body: [field("Name", { name: "name", required: true, maxlength: 120 }), h("p", { class: "quiet" }, "The current filters and sort are kept together.")],
    onSave: async ({ name }) => {
      const reply = await put("/edits/saved-searches", { name, filters, sort });
      toast("Search saved.", { label: "Undo", run: () => turn(reply.id, "undo") });
      edited();
    },
  });
}
