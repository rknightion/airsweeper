const root = document.documentElement;
const theme = document.querySelector("#theme");
const prefersDark = matchMedia("(prefers-color-scheme: dark)");
try { root.style.colorScheme = localStorage.collectionTheme || "light dark"; } catch {}
function darkTheme() {
  return root.style.colorScheme === "dark" ||
    (root.style.colorScheme !== "light" && prefersDark.matches);
}
function showTheme() {
  theme.textContent = darkTheme() ? "Theme: dark" : "Theme: light";
}
theme.onclick = () => {
  root.style.colorScheme = darkTheme() ? "light" : "dark";
  try { localStorage.collectionTheme = root.style.colorScheme; } catch {}
  showTheme();
};
showTheme();
prefersDark.addEventListener("change", showTheme);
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
