(() => {
  const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
  const list = document.getElementById("config-list");
  const editor = document.getElementById("config-editor");
  const kindInput = document.getElementById("config-kind");
  const draftSource = document.getElementById("draft-source");
  const nameInput = document.getElementById("config-name");
  const jsonInput = document.getElementById("config-json");
  const draftStatus = document.getElementById("draft-status");
  const editorStatus = document.getElementById("editor-status");
  const editorTitle = document.getElementById("editor-title");
  const jobHelp = document.getElementById("job-help");
  const examples = JSON.parse(document.getElementById("config-examples").textContent);
  let activeConfigId = null;

  function updateJobHelp() {
    jobHelp.hidden = kindInput.value !== "job";
  }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("Accept", "application/json");
    if (options.method && options.method !== "GET") {
      headers.set("X-CSRF-Token", csrfToken);
      if (options.body) headers.set("Content-Type", "application/json");
    }
    const response = await fetch(path, { ...options, headers });
    if (response.status === 204) return null;
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `Request failed (${response.status}).`);
    return payload;
  }

  function setStatus(element, message, isError = false) {
    element.textContent = message;
    element.classList.toggle("error", isError);
  }

  function addCell(row, text) {
    const cell = document.createElement("td");
    cell.textContent = text;
    row.appendChild(cell);
  }

  function renderConfigs(configs) {
    list.replaceChildren();
    if (!configs.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 4;
      cell.textContent = "No automation configs saved yet.";
      row.appendChild(cell);
      list.appendChild(row);
      return;
    }
    for (const config of configs) {
      const row = document.createElement("tr");
      addCell(row, config.name);
      addCell(row, config.kind);
      addCell(row, config.updated_at);
      const actions = document.createElement("td");
      actions.className = "actions";
      for (const [label, attribute, className] of [
        ["Edit", "data-edit", "secondary"],
        ...(config.kind === "workflow" ? [[
          config.enabled ? "Disable" : "Enable",
          config.enabled ? "data-disable-config" : "data-enable-config",
          "secondary"]] : []),
        ["Delete", "data-delete", "link danger"],
      ]) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        button.className = className;
        button.setAttribute(attribute, config.id);
        actions.appendChild(button);
      }
      row.appendChild(actions);
      list.appendChild(row);
    }
  }

  async function refreshConfigs() {
    const result = await request("/api/automation/configs");
    renderConfigs(result.configs);
    document.dispatchEvent(new CustomEvent("cliosight:configs-changed"));
  }

  // Shared with automation-runs.js, which loads after this file.
  window.cliosightAutomation = { request, setStatus, addCell };

  function openEditor(config, id = null) {
    activeConfigId = id;
    kindInput.value = config.kind;
    updateJobHelp();
    nameInput.value = config.name || "";
    jsonInput.value = JSON.stringify(config.config, null, 2);
    editorTitle.textContent = id === null ? "Review your draft" : "Edit config";
    setStatus(editorStatus, "");
    editor.hidden = false;
    editor.scrollIntoView({ behavior: "smooth", block: "start" });
    nameInput.focus();
  }

  document.getElementById("generate-draft").addEventListener("click", async () => {
    const source = draftSource.value;
    if (source !== "model") {
      if (source === "example") {
        openEditor({ kind: kindInput.value, name: "", config: examples[kindInput.value] });
        setStatus(draftStatus, "Example loaded. Edit the values, then save or discard.");
        return;
      }
      const workflows = {
        integrity: ["Account integrity check", "Integrity example loaded. Review the checks, then save or discard."],
        backup: ["Account database backup", "Backup example loaded. Review its coverage, then save or discard."],
        daily_easy: ["Easy local model scores", "Easy workflow loaded. Review each target and review policy before saving."],
        genai_summary: ["GenAI closed-day summary", "Summary workflow loaded. Review it before saving; no data is deleted."],
        genai_pipeline: ["GenAI Easy Medium Hard", "Pipeline loaded. Review language policies, roles and targets. Nothing is run or scheduled."],
      };
      if (!Object.hasOwn(workflows, source)) {
        setStatus(draftStatus, "Unknown draft source.", true);
        return;
      }
      const [name, message] = workflows[source];
      openEditor({ kind: "workflow", name, config: examples[source] });
      setStatus(draftStatus, message);
      return;
    }
    setStatus(draftStatus, "Generating a draft with the local model...");
    try {
      const prompt = document.getElementById("config-prompt").value;
      const result = await request("/api/automation/drafts", {
        method: "POST",
        body: JSON.stringify({ kind: kindInput.value, prompt }),
      });
      openEditor(
        { kind: result.kind, name: prompt.trim().slice(0, 200), config: result.config },
      );
      setStatus(draftStatus, `Draft created with ${result.model}. It has not been saved or run.`);
    } catch (error) {
      setStatus(draftStatus, error.message, true);
    }
  });

  document.getElementById("save-config").addEventListener("click", async () => {
    setStatus(editorStatus, "Validating and saving...");
    try {
      const payload = {
        kind: kindInput.value,
        name: nameInput.value,
        config: JSON.parse(jsonInput.value),
      };
      const path = activeConfigId === null
        ? "/api/automation/configs"
        : `/api/automation/configs/${activeConfigId}`;
      const saved = await request(path, {
        method: activeConfigId === null ? "POST" : "PUT",
        body: JSON.stringify(payload),
      });
      activeConfigId = saved.id;
      editorTitle.textContent = "Edit config";
      setStatus(editorStatus, "Saved.");
      await refreshConfigs();
    } catch (error) {
      setStatus(editorStatus, error.message, true);
    }
  });

  document.getElementById("discard-config").addEventListener("click", () => {
    activeConfigId = null;
    editor.hidden = true;
    nameInput.value = "";
    jsonInput.value = "";
    setStatus(draftStatus, "Unsaved changes discarded.");
  });

  kindInput.addEventListener("change", updateJobHelp);
  document.querySelectorAll("[data-config-kind]").forEach((link) => {
    link.addEventListener("click", (event) => {
      if (!editor.hidden && kindInput.value !== link.dataset.configKind) {
        event.preventDefault();
        setStatus(editorStatus, "Save or discard this config before choosing another type.", true);
        editor.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      kindInput.value = link.dataset.configKind;
      updateJobHelp();
    });
  });
  updateJobHelp();

  list.addEventListener("click", async (event) => {
    const editButton = event.target.closest("[data-edit]");
    const deleteButton = event.target.closest("[data-delete]");
    const lifecycleButton = event.target.closest("[data-disable-config], [data-enable-config]");
    try {
      if (editButton) {
        const result = await request(`/api/automation/configs/${editButton.dataset.edit}`);
        openEditor(result, result.id);
      } else if (lifecycleButton) {
        const id = lifecycleButton.dataset.disableConfig || lifecycleButton.dataset.enableConfig;
        const action = lifecycleButton.dataset.disableConfig ? "disable" : "enable";
        await request(`/api/automation/configs/${id}/${action}`, { method: "POST" });
        await refreshConfigs();
      } else if (deleteButton && window.confirm("Delete this automation config?")) {
        await request(`/api/automation/configs/${deleteButton.dataset.delete}`, {
          method: "DELETE",
        });
        await refreshConfigs();
      }
    } catch (error) {
      setStatus(draftStatus, error.message, true);
    }
  });

  refreshConfigs().catch((error) => setStatus(draftStatus, error.message, true));
})();
