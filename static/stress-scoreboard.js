(() => {
  const rows = document.getElementById("scoreboard-rows");
  const chart = document.getElementById("scoreboard-chart");
  const status = document.getElementById("scoreboard-status");
  const refresh = document.getElementById("scoreboard-refresh");
  const visibleCount = document.getElementById("scoreboard-visible-count");
  const runCount = document.getElementById("scoreboard-run-count");
  const demoCount = document.getElementById("scoreboard-demo-count");
  const paginations = document.querySelectorAll(".scoreboard-pagination");
  const filters = {
    source: document.getElementById("scoreboard-source"),
    model: document.getElementById("scoreboard-model"),
    difficulty: document.getElementById("scoreboard-difficulty"),
    language: document.getElementById("scoreboard-language"),
  };
  let loading = false;
  let entries = [];
  let updatedAt = "";
  let loadError = "";
  const modelColors = new Map();
  const colorCount = 12;
  const pageSize = 15;
  let currentPage = 1;

  function modelLabel(model) {
    const label = document.createElement("span");
    label.className = `scoreboard-model model-color-${modelColors.get(model)}`;
    const swatch = document.createElement("span");
    swatch.className = "scoreboard-model-swatch";
    swatch.setAttribute("aria-hidden", "true");
    label.append(swatch, document.createTextNode(model));
    return label;
  }

  function groupLabel(entry) {
    const label = document.createElement("span");
    if (entry.source !== "demo") {
      label.textContent = entry.label;
      return label;
    }
    const badge = document.createElement("span");
    const difficulty = entry.difficulty.toLowerCase();
    badge.className = `scoreboard-difficulty difficulty-${["easy", "medium", "hard"].includes(difficulty) ? difficulty : "other"}`;
    badge.textContent = entry.difficulty;
    label.append("Demo · ", badge, ` · ${entry.language}`);
    return label;
  }

  function cell(row, value) {
    const element = document.createElement("td");
    element.textContent = value;
    row.appendChild(element);
    return element;
  }

  function populateFilter(select, values, placeholder) {
    const previous = select.value;
    select.replaceChildren(new Option(placeholder, ""));
    [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b))
      .forEach((value) => select.add(new Option(value, value)));
    if ([...select.options].some((option) => option.value === previous)) select.value = previous;
  }

  function render() {
    const visible = entries.filter((entry) => Object.entries(filters).every(
      ([key, select]) => !select.value || entry[key] === select.value
    ));
    visibleCount.textContent = String(visible.length);
    runCount.textContent = String(visible.filter((entry) => entry.source === "run").length);
    demoCount.textContent = String(visible.filter((entry) => entry.source === "demo").length);
    const pageCount = Math.max(1, Math.ceil(visible.length / pageSize));
    currentPage = Math.min(currentPage, pageCount);
    const start = (currentPage - 1) * pageSize;
    const pageEntries = visible.slice(start, start + pageSize);
    paginations.forEach((navigation) => {
      navigation.hidden = pageCount === 1;
      navigation.querySelector(".scoreboard-prev").disabled = currentPage === 1;
      navigation.querySelector(".scoreboard-next").disabled = currentPage === pageCount;
      navigation.querySelector(".scoreboard-page-label").textContent = `Page ${currentPage} of ${pageCount}`;
    });
    const nextRows = document.createDocumentFragment();
    const nextChart = document.createDocumentFragment();
    for (const run of pageEntries) {
      const row = document.createElement("tr");
      cell(row, run.day);
      cell(row, "").appendChild(modelLabel(run.model));
      cell(row, "").appendChild(groupLabel(run));
      cell(row, `${run.passed} / ${run.tests}`);
      cell(row, `${run.score_percent}%`);
      const link = document.createElement("a");
      link.href = run.report_url;
      link.textContent = "View";
      link.setAttribute("aria-label", `View report ${run.label}`);
      cell(row, "").appendChild(link);
      nextRows.appendChild(row);

      const bar = document.createElement("div");
      bar.className = `scoreboard-bar model-color-${modelColors.get(run.model)}`;
      const label = document.createElement("div");
      label.className = "scoreboard-bar-label";
      label.append(`${run.day} · `, modelLabel(run.model), " · ", groupLabel(run),
        `: ${run.score_percent}% (${run.passed} / ${run.tests} reported)`);
      const meter = document.createElement("progress");
      meter.max = 100;
      meter.value = run.score_percent;
      meter.setAttribute("aria-label", label.textContent);
      bar.append(label, meter);
      nextChart.appendChild(bar);
    }
    if (!visible.length) {
      const row = document.createElement("tr");
      const message = cell(row, entries.length ? "No results match these filters." : "No complete-run reports received yet.");
      message.colSpan = 6;
      nextRows.appendChild(row);
      const empty = document.createElement("p");
      empty.textContent = entries.length ? "No matching results to chart." : "A chart will appear when results are available.";
      nextChart.appendChild(empty);
    }
    rows.replaceChildren(nextRows);
    chart.replaceChildren(nextChart);
    const range = visible.length > pageSize
      ? `Showing ${start + 1}–${start + pageEntries.length} of ${visible.length} filtered result(s) (${entries.length} total).`
      : `Showing ${visible.length} of ${entries.length} result(s).`;
    status.textContent = loadError
      ? `Scoreboard refresh failed: ${loadError}. Displayed data may be stale.`
      : updatedAt ? `${range} Updated ${updatedAt}.`
      : "Loading scoreboard…";
  }

  async function update() {
    if (loading) return;
    loading = true;
    refresh.disabled = true;
    try {
      const response = await fetch("/api/stress-scoreboard", { cache: "no-store" });
      if (!response.ok) throw new Error(`Request failed (${response.status})`);
      const data = await response.json();
      loadError = "";
      entries = [
        ...data.runs.map((run) => ({ ...run, source: "run", label: run.run_id })),
        ...data.demo_groups.map((group) => ({ ...group, source: "demo", label: `Demo · ${group.difficulty} · ${group.language}` })),
      ];
      [...new Set(entries.map((entry) => entry.model))].sort((a, b) => a.localeCompare(b))
        .forEach((model) => {
          if (!modelColors.has(model)) modelColors.set(model, modelColors.size % colorCount);
        });
      populateFilter(filters.model, entries.map((entry) => entry.model), "All models");
      populateFilter(filters.difficulty, entries.map((entry) => entry.difficulty), "All difficulties");
      populateFilter(filters.language, entries.map((entry) => entry.language), "All languages");
      updatedAt = new Date().toLocaleTimeString();
      render();
    } catch (error) {
      loadError = error.message;
      status.textContent = `Scoreboard refresh failed: ${loadError}. Displayed data may be stale.`;
    } finally {
      loading = false;
      refresh.disabled = false;
    }
  }

  refresh.addEventListener("click", update);
  paginations.forEach((navigation) => {
    navigation.querySelector(".scoreboard-prev").addEventListener("click", () => { currentPage--; render(); });
    navigation.querySelector(".scoreboard-next").addEventListener("click", () => { currentPage++; render(); });
  });
  Object.values(filters).forEach((select) => select.addEventListener("change", () => {
    currentPage = 1;
    render();
  }));
  update();
  setInterval(update, 15000);
})();
