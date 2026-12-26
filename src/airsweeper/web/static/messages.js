// Private, point-in-time snapshot. Filter values stay on this page, not in the URL.
export async function messages(view, el, get, table, current) {
  const field = (name, label, type = "text") => el("label", {}, label,
    el("input", { type, name, min: type === "number" ? "0" : undefined }));
  const form = el("form", { class: "controls call-filters expanded" },
    field("type", "Protocol"), field("from", "From (UTC)", "datetime-local"),
    field("to", "Until (UTC)", "datetime-local"), field("low", "Low (Hz)", "number"),
    field("high", "High (Hz)", "number"), el("button", { class: "primary" }, "Filter"));
  const results = el("div");
  const status = el("p", { class: "quiet", role: "status" });
  view.replaceChildren(el("section", { class: "panel" }, el("h1", {}, "Messages"),
    el("p", {}, "Private snapshot. Only checked, clear reports appear here."), form, status), results);

  function picture(row) {
    const href = `api/messages/pictures/${row.picture}`;
    const label = `${row.mode} · ${row.utc}`;
    const preview = el("a", { href });
    preview.append(el("img", { src: href, width: 180, alt: `${row.mode} picture`, loading: "lazy",
      onerror: () => preview.replaceWith(el("span", { class: "quiet" }, "Picture unavailable")) }));
    return el("div", {}, preview, el("p", {}, label));
  }

  let turn = 0;
  async function load() {
    const mine = ++turn;
    status.textContent = "Loading messages…";
    results.replaceChildren();
    try {
      const { items, pictures } = await get("messages", Object.fromEntries(new FormData(form)));
      if (!current() || mine !== turn) return;
      status.textContent = items.length ? "Newest first. Up to 50 messages and 8 pictures." : "No matching messages in this snapshot.";
      if (pictures.length) results.append(el("section", { class: "panel" }, el("h2", {}, "Satellite pictures"),
        el("div", { class: "controls" }, pictures.map(picture))));
      if (items.length) results.append(el("section", { class: "panel" }, table(
        [["Time (UTC)"], ["Protocol"], ["Frequency (Hz)", { num: true }], ["Check passed"], ["Decoded fields"]],
        items.map(row => ({ cells: [row.utc.replace("T", " ").replace(/\.0+Z$/, ""), row.mode, String(row.hz), row.check,
          Object.entries(row.fields).map(([key, value]) => `${key}: ${value}`).join(" · ")] })))));
    } catch (error) {
      if (current() && mine === turn) status.textContent = error.message;
    }
  }
  form.addEventListener("submit", event => { event.preventDefault(); load(); });
  await load();
}
