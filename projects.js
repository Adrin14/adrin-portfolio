(() => {
  const tabs = document.querySelectorAll(".filter-tab");
  const cards = Array.from(document.querySelectorAll(".archive-card"));
  const grid = document.getElementById("archive-grid");

  const statTotal = document.getElementById("stat-total");
  const statAiml = document.getElementById("stat-aiml");
  const statFullstackAi = document.getElementById("stat-fullstack-ai");
  const allTab = document.querySelector('.filter-tab[data-filter="all"]');

  if (!tabs.length || !cards.length) return;

  function normalizeCategory(value) {
    return String(value || "")
      .trim()
      .toLowerCase()
      .replace(/\s+/g, " ");
  }

  function getCategories(card) {
    const raw = [card.dataset.categories, card.dataset.category]
      .filter(Boolean)
      .join(" ");
    return raw
      .split(/[\s,]+/)
      .map((item) => normalizeCategory(item))
      .filter(Boolean);
  }

  function syncCounts() {
    const totalCount = cards.length;
    const aimlCount = cards.filter((c) => getCategories(c).includes("ai-ml")).length;
    const fullstackAiCount = cards.filter((c) => c.dataset.fullstackAi === "true").length;

    if (statTotal) statTotal.textContent = String(totalCount).padStart(2, "0");
    if (statAiml) statAiml.textContent = String(aimlCount).padStart(2, "0");
    if (statFullstackAi) statFullstackAi.textContent = String(fullstackAiCount).padStart(2, "0");
    if (allTab) allTab.textContent = `ALL (${totalCount})`;
  }

  function applyFilter(rawFilter) {
    const filter = normalizeCategory(rawFilter) || "all";
    let visible = 0;

    cards.forEach((card) => {
      const categories = getCategories(card);
      const match = filter === "all" || categories.includes(filter);
      card.hidden = !match;
      card.classList.remove("is-entering");

      if (match) {
        void card.offsetWidth;
        card.classList.add("is-entering");
        visible++;
      }
    });

    if (grid) {
      grid.classList.toggle("is-filtered", filter !== "all");
      grid.classList.toggle("is-single", visible === 1);
    }
  }

  syncCounts();
  applyFilter("all");

  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      tabs.forEach((btn) => {
        btn.classList.remove("is-active");
        btn.setAttribute("aria-selected", "false");
      });
      tab.classList.add("is-active");
      tab.setAttribute("aria-selected", "true");
      applyFilter(tab.dataset.filter || "all");
    });
  });
})();
