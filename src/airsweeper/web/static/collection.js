const root = document.documentElement;
try { root.style.colorScheme = localStorage.collectionTheme || "light dark"; } catch {}
document.querySelector("#theme").onclick = () => {
  const dark = root.style.colorScheme === "dark" ||
    (root.style.colorScheme !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
  root.style.colorScheme = dark ? "light" : "dark";
  try { localStorage.collectionTheme = root.style.colorScheme; } catch {}
};
const filters = document.querySelector("section");
if (filters) {
  const [query, level, band, audio] = filters.querySelectorAll("input,select");
  const cards = document.querySelectorAll(".card");
  function filter() {
    let count = 0;
    const words = query.value.toLowerCase().trim().split(/\s+/);
    for (const card of cards) {
      const data = card.dataset;
      const text = (card.textContent + " " + data.search).toLowerCase();
      card.hidden = (level.value && level.value !== data.level) ||
        (band.value && band.value !== data.band) ||
        (audio.checked && data.audio !== "1") || !words.every(word => text.includes(word));
      if (!card.hidden) count++;
    }
    document.querySelector("#total").textContent = count + " of " + cards.length + " entries";
  }
  filters.addEventListener("input", filter);
  filter();
}
