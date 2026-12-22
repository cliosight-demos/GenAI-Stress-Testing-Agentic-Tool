(() => {
  const { request, setStatus, addCell } = window.cliosightAutomation;
  const examples = JSON.parse(document.getElementById("trigger-examples").textContent);
  const workflowInput = document.getElementById("run-workflow");
  const kindInput = document.getElementById("start-kind");
  const nameField = document.getElementById("trigger-name-field");
  const nameInput = document.getElementById("trigger-name");
  const jsonInput = document.getElementById("start-json");
  const jsonLabel = document.getElementById("start-json-label");
  const help = document.getElementById("start-help");
  const submit = document.getElementById("start-submit");
  const cancelEdit = document.getElementById("start-cancel-edit");
  const startStatus = document.getElementById("start-status");
  const runStatus = document.getElementById("run-status");
  const webhookDetails = document.getElementById("webhook-details");
  const triggerList = document.getElementById("trigger-list");
  const runList = document.getElementById("run-list");
  const runDetail = document.getElementById("run-detail");
  const eventList = document.getElementById("event-list");
  const archiveList = document.getElementById("event-archive-list");
  const archiveStatus = document.getElementById("event-archive-status");
  const archiveDetail = document.getElementById("event-archive-detail");
  const moreArchives = document.getElementById("more-event-archives");
  const moreEvents = document.getElementById("more-archived-events");
  const archiveButton = document.getElementById("archive-events");
  let workflows = [];
  let triggers = [];
  let editingTriggerId = null;
  let refreshTimer = null;
  let nextArchive = null;
  let selectedArchive = null;
  let nextEvent = null;
  let archivedEvents = [];

  const helpText = {
    now: "Fill in the workflow's inputs, then select Run now. The run joins the queue and appears under Runs.",
    cron: "\"expression\" has five fields: minute, hour, day of month, month, day of week. "
      + "\"0 9 * * 1-5\" means 09:00 from Monday to Friday in the chosen timezone.",
    interval: "\"every_seconds\" is the gap between starts (at least 60). If the worker was stopped, "
      + "missed times are skipped, not replayed.",
    one_time: "\"run_at\" is one date and time with a timezone offset such as +05:30. "
      + "The trigger switches itself off after it starts the workflow.",
    event: "\"event_type\" can be dataset.created, dataset.updated, report.created, report.updated, "
      + "or a custom name such as custom.order_paid that your code publishes. \"filter\" keeps only "
      + "matching events. An input can take its value from the event: {\"event\": \"report_id\"}. "
      + "Changes made by a workflow do not start other workflows.",
    email: "The mail server on this machine delivers messages to a local mailbox that the worker reads. "
      + "\"to\" is the receiving address; \"from\" and \"subject_contains\" are optional. "
      + "A sender address can be forged, so do not treat it as proof of identity.",
    webhook: "Saving creates a URL and a secret. The other system sends a signed POST with a JSON body. "
      + "An input can take its value from that body: {\"event\": \"report_id\"}.",
  };

  function inputNames(value, names = new Set()) {
    if (Array.isArray(value)) {
      value.forEach((item) => inputNames(item, names));
    } else if (value && typeof value === "object") {
      const keys = Object.keys(value);
      if (keys.length === 1 && keys[0] === "input" && typeof value.input === "string") {
        names.add(value.input);
      }
      keys.forEach((key) => inputNames(value[key], names));
    }
    return names;
  }

  function selectedWorkflow() {
    return workflows.find((item) => String(item.id) === workflowInput.value);
  }

  // Start from the example, but list exactly the selected workflow's inputs.
  function starterInputs(exampleInputs) {
    const workflow = selectedWorkflow();
    const inputs = {};
    if (workflow) {
      [...inputNames(workflow.config)].sort().forEach((name) => {
        inputs[name] = name in exampleInputs ? exampleInputs[name] : "";
      });
    }
    return inputs;
  }

  function showStarter() {
    submit.disabled = !selectedWorkflow()?.enabled;
    const kind = kindInput.value;
    const isRun = kind === "now";
    if (!workflows.length) {
      help.textContent = "No workflows saved yet. Above, select Workflow under Config type, "
        + "choose Start from an example, then name, review, and save it.";
    } else if (!workflows.some((workflow) => workflow.enabled)) {
      help.textContent = "All saved workflows are disabled. Enable one under Saved configs to run or schedule it.";
    } else {
      help.textContent = helpText[kind];
    }
    nameField.hidden = isRun;
    jsonLabel.textContent = isRun ? "Workflow inputs (JSON)" : "Trigger definition (JSON)";
    submit.textContent = isRun ? "Run now" : (editingTriggerId === null ? "Save trigger" : "Save changes");
    cancelEdit.hidden = editingTriggerId === null;
    if (editingTriggerId !== null) return;
    let starter;
    if (isRun) {
      starter = starterInputs({});
    } else {
      starter = JSON.parse(JSON.stringify(examples[kind]));
      starter.inputs = starterInputs(starter.inputs);
      if (kind === "one_time") {
        const tomorrow = new Date(Date.now() + 24 * 60 * 60 * 1000);
        starter.schedule.run_at = tomorrow.toISOString().slice(0, 19) + "Z";
      }
    }
    jsonInput.value = JSON.stringify(starter, null, 2);
  }

  function stopEditing() {
    editingTriggerId = null;
    nameInput.value = "";
    showStarter();
  }

  function when(value) {
    return value ? new Date(value).toLocaleString() : "";
  }

  function describe(trigger) {
    const definition = trigger.definition;
    if (trigger.kind === "webhook") return `Webhook: ${trigger.webhook_url}`;
    if (trigger.kind === "event") {
      const filter = definition.filter && Object.keys(definition.filter).length
        ? ` where ${JSON.stringify(definition.filter)}` : "";
      return `Event ${definition.event_type}${filter}`;
    }
    const schedule = definition.schedule;
    if (schedule.type === "cron") return `Cron "${schedule.expression}" (${schedule.timezone})`;
    if (schedule.type === "interval") return `Every ${schedule.every_seconds} seconds`;
    return `Once at ${when(schedule.run_at)}`;
  }

  function emptyRow(list, columns, message) {
    list.replaceChildren();
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = columns;
    cell.textContent = message;
    row.appendChild(cell);
    list.appendChild(row);
  }

  function addActions(row, actions) {
    const cell = document.createElement("td");
    cell.className = "actions";
    for (const [label, attribute, value, className] of actions) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.className = className;
      button.setAttribute(attribute, value);
      cell.appendChild(button);
    }
    row.appendChild(cell);
  }

  function renderWorkflows() {
    const previous = workflowInput.value;
    workflowInput.replaceChildren();
    if (!workflows.length) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "No workflows saved";
      workflowInput.appendChild(option);
    }
    for (const workflow of workflows) {
      const option = document.createElement("option");
      option.value = workflow.id;
      option.textContent = workflow.enabled ? workflow.name : `${workflow.name} (disabled)`;
      option.disabled = !workflow.enabled;
      workflowInput.appendChild(option);
    }
    const selected = workflows.find((item) => item.enabled && String(item.id) === previous);
    if (!selected && editingTriggerId !== null) stopEditing();
    workflowInput.value = (selected || workflows.find((item) => item.enabled))?.id ?? "";
    showStarter();
  }

  function renderTriggers() {
    if (!triggers.length) {
      emptyRow(triggerList, 6, "No workflow triggers yet.");
      return;
    }
    triggerList.replaceChildren();
    for (const trigger of triggers) {
      const row = document.createElement("tr");
      addCell(row, trigger.name);
      addCell(row, trigger.workflow_name);
      addCell(row, describe(trigger));
      addCell(row, when(trigger.next_run_at));
      addCell(row, !trigger.workflow_enabled ? "Workflow disabled" : trigger.enabled ? "Active" : "Paused");
      const actions = trigger.workflow_enabled ? [
        ["Edit", "data-edit-trigger", trigger.id, "secondary"],
        [trigger.enabled ? "Pause" : "Resume", trigger.enabled ? "data-pause" : "data-resume",
          trigger.id, "secondary"],
      ] : [];
      actions.push(["Delete", "data-delete-trigger", trigger.id, "link danger"]);
      addActions(row, actions);
      triggerList.appendChild(row);
    }
  }

  function renderRuns(runs) {
    if (!runs.length) {
      emptyRow(runList, 7, "No runs yet.");
      return;
    }
    runList.replaceChildren();
    for (const run of runs) {
      const row = document.createElement("tr");
      addCell(row, `#${run.id}`);
      addCell(row, run.workflow_name);
      addCell(row, run.started_by);
      const enabled = workflows.some((item) => item.id === run.workflow_config_id && item.enabled);
      addCell(row, !enabled && run.status === "queued" ? "queued (workflow disabled)" : run.status);
      addCell(row, when(run.queued_at));
      addCell(row, when(run.finished_at));
      const actions = [["Details", "data-run-detail", run.id, "secondary"]];
      if (run.status === "queued") actions.push(["Cancel", "data-cancel-run", run.id, "link danger"]);
      if (run.status === "queued" || run.status === "running") {
        actions.push(["Pause", "data-pause-run", run.id, "secondary"]);
      }
      if (run.status === "paused" && enabled) actions.push(["Resume", "data-resume-run", run.id, "secondary"]);
      if (["queued", "running", "pausing", "paused"].includes(run.status)) {
        actions.push(["Stop", "data-stop-run", run.id, "link danger"]);
      }
      if (enabled && (run.status === "failed" || run.status === "cancelled")) {
        actions.push(["Retry", "data-retry-run", run.id, "secondary"]);
      }
      addActions(row, actions);
      runList.appendChild(row);
    }
  }

  function renderEvents(items) {
    if (!items.length) {
      emptyRow(eventList, 5, "No events yet.");
      return;
    }
    eventList.replaceChildren();
    for (const item of items) {
      const row = document.createElement("tr");
      addCell(row, when(item.created_at));
      addCell(row, item.event_type);
      addCell(row, item.source);
      addCell(row, String(item.runs_queued));
      const text = JSON.stringify(item.payload);
      addCell(row, text.length > 200 ? `${text.slice(0, 200)}...` : text);
      row.lastChild.className = "table-cell";
      eventList.appendChild(row);
    }
  }

  async function loadArchives(append = false) {
    const before = append ? `&before=${nextArchive}` : "";
    const result = await request(`/api/automation/event-archives?limit=50${before}`);
    if (!append) archiveList.replaceChildren();
    if (!append && !result.archives.length) {
      emptyRow(archiveList, 4, "No event archives yet.");
    } else {
      for (const archive of result.archives) {
        const row = document.createElement("tr");
        addCell(row, when(archive.archived_at));
        addCell(row, when(archive.expires_at));
        addCell(row, String(archive.count));
        addActions(row, [["View", "data-view-archive", archive.id, "secondary"]]);
        const link = document.createElement("a");
        link.href = `/api/automation/event-archives/${archive.id}/download`;
        link.textContent = "Download JSON";
        link.className = "button secondary";
        row.lastChild.appendChild(link);
        archiveList.appendChild(row);
      }
    }
    nextArchive = result.next_before;
    moreArchives.hidden = nextArchive === null;
  }

  async function loadArchivedEvents(append = false) {
    const before = append ? `&before=${nextEvent}` : "";
    const result = await request(`/api/automation/event-archives/${selectedArchive}?limit=25${before}`);
    archivedEvents = append ? archivedEvents.concat(result.events) : result.events;
    archiveDetail.textContent = JSON.stringify({ archive: result.archive, events: archivedEvents }, null, 2);
    archiveDetail.hidden = false;
    nextEvent = result.next_before;
    moreEvents.hidden = nextEvent === null;
  }

  archiveButton.addEventListener("click", async () => {
    const input = document.getElementById("event-retention");
    if (!input.reportValidity()) return;
    archiveButton.disabled = true;
    try {
      const archive = await request("/api/automation/event-archives", {
        method: "POST",
        body: JSON.stringify({ retention_days: Number(input.value) }),
      });
      selectedArchive = null;
      archiveDetail.hidden = true;
      moreEvents.hidden = true;
      setStatus(archiveStatus, `Archived ${archive.count} event(s).`);
      try {
        await Promise.all([refreshActivity(), loadArchives()]);
      } catch (error) {
        setStatus(archiveStatus, `Archived ${archive.count} event(s), but refresh failed: ${error.message}`, true);
      }
    } catch (error) {
      setStatus(archiveStatus, error.message, true);
    } finally {
      archiveButton.disabled = false;
    }
  });

  archiveList.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-view-archive]");
    if (!button) return;
    selectedArchive = button.dataset.viewArchive;
    try {
      await loadArchivedEvents();
      setStatus(archiveStatus, "");
    } catch (error) {
      archiveDetail.hidden = true;
      moreEvents.hidden = true;
      setStatus(archiveStatus, error.message, true);
    }
  });
  moreArchives.addEventListener("click", () => {
    loadArchives(true).catch((error) => setStatus(archiveStatus, error.message, true));
  });
  moreEvents.addEventListener("click", () => {
    loadArchivedEvents(true).catch((error) => setStatus(archiveStatus, error.message, true));
  });

  async function refreshWorkflows() {
    workflows = (await request("/api/automation/configs?kind=workflow")).configs;
    renderWorkflows();
  }

  async function refreshTriggers() {
    triggers = (await request("/api/automation/triggers")).triggers;
    renderTriggers();
  }

  async function refreshActivity() {
    window.clearTimeout(refreshTimer);
    const [runs, recent] = await Promise.all([
      request("/api/automation/runs?limit=25"),
      request("/api/automation/events?limit=15"),
    ]);
    renderRuns(runs.runs);
    renderEvents(recent.events);
    // Keep the page current while work is waiting or in progress.
    const active = runs.runs.some((run) =>
      ["queued", "running", "pausing", "stopping"].includes(run.status));
    refreshTimer = window.setTimeout(refresh, active ? 3000 : 15000);
  }

  function refresh() {
    Promise.all([refreshTriggers(), refreshActivity()])
      .catch((error) => setStatus(runStatus, error.message, true));
  }

  submit.addEventListener("click", async () => {
    const workflow = selectedWorkflow();
    webhookDetails.hidden = true;
    if (!workflow) return;
    try {
      const value = JSON.parse(jsonInput.value);
      if (kindInput.value === "now") {
        const run = await request(`/api/automation/workflows/${workflow.id}/runs`, {
          method: "POST",
          body: JSON.stringify({ inputs: value }),
        });
        setStatus(startStatus, `Run #${run.id} is waiting for the worker. Follow it under Runs.`);
      } else {
        const saved = await request(
          editingTriggerId === null
            ? "/api/automation/triggers" : `/api/automation/triggers/${editingTriggerId}`,
          {
            method: editingTriggerId === null ? "POST" : "PUT",
            body: JSON.stringify({
              name: nameInput.value, workflow_config_id: workflow.id, definition: value,
            }),
          },
        );
        if (saved.webhook_secret) {
          document.getElementById("webhook-url").textContent = saved.webhook_url;
          document.getElementById("webhook-secret").textContent = saved.webhook_secret;
          webhookDetails.hidden = false;
        }
        setStatus(startStatus, `Trigger "${saved.name}" saved.`);
        stopEditing();
      }
      refresh();
    } catch (error) {
      setStatus(startStatus, error.message, true);
    }
  });

  cancelEdit.addEventListener("click", () => {
    stopEditing();
    setStatus(startStatus, "Edit cancelled.");
  });

  kindInput.addEventListener("change", () => {
    editingTriggerId = null;
    showStarter();
  });
  workflowInput.addEventListener("change", showStarter);

  triggerList.addEventListener("click", async (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    try {
      if (button.dataset.editTrigger) {
        const trigger = triggers.find((item) => String(item.id) === button.dataset.editTrigger);
        editingTriggerId = trigger.id;
        workflowInput.value = trigger.workflow_config_id;
        const definition = trigger.definition;
        kindInput.value = trigger.kind === "schedule" ? definition.schedule.type
          : (definition.event_type === "email.received" ? "email" : trigger.kind);
        nameInput.value = trigger.name;
        jsonInput.value = JSON.stringify(definition, null, 2);
        showStarter();
        nameInput.scrollIntoView({ behavior: "smooth", block: "center" });
        return;
      }
      if (button.dataset.pause || button.dataset.resume) {
        const action = button.dataset.pause ? "pause" : "resume";
        const id = button.dataset.pause || button.dataset.resume;
        await request(`/api/automation/triggers/${id}/${action}`, { method: "POST" });
      } else if (button.dataset.deleteTrigger && window.confirm("Delete this workflow trigger?")) {
        await request(`/api/automation/triggers/${button.dataset.deleteTrigger}`, { method: "DELETE" });
        if (String(editingTriggerId) === button.dataset.deleteTrigger) stopEditing();
      }
      await refreshTriggers();
    } catch (error) {
      setStatus(startStatus, error.message, true);
    }
  });

  runList.addEventListener("click", async (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    try {
      if (button.dataset.runDetail) {
        const run = await request(`/api/automation/runs/${button.dataset.runDetail}`);
        runDetail.textContent = JSON.stringify(run, null, 2);
        runDetail.hidden = false;
        return;
      }
      const id = button.dataset.cancelRun || button.dataset.retryRun || button.dataset.pauseRun
        || button.dataset.resumeRun || button.dataset.stopRun;
      const action = button.dataset.cancelRun ? "cancel"
        : button.dataset.retryRun ? "retry"
        : button.dataset.pauseRun ? "pause"
        : button.dataset.resumeRun ? "resume" : "stop";
      await request(`/api/automation/runs/${id}/${action}`, { method: "POST" });
      setStatus(runStatus, `Run #${id}: ${action} requested.`);
      await refreshActivity();
    } catch (error) {
      setStatus(runStatus, error.message, true);
    }
  });

  document.getElementById("refresh-runs").addEventListener("click", refresh);
  // Saving or deleting a workflow config changes the choices here.
  document.addEventListener("cliosight:configs-changed", () => {
    loadArchives().catch((error) => setStatus(archiveStatus, error.message, true));
    Promise.all([refreshWorkflows().then(refreshActivity), refreshTriggers()])
      .catch((error) => setStatus(startStatus, error.message, true));
  });
  Promise.all([refreshWorkflows().then(refreshActivity), refreshTriggers()])
    .catch((error) => setStatus(runStatus, error.message, true));
})();
