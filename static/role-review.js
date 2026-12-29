(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const scope = document.getElementById("role-review-scope");
  const list = document.getElementById("role-evidence-list");
  const input = document.getElementById("role-evidence-json");
  const detail = document.getElementById("role-evidence-detail");
  const status = document.getElementById("role-evidence-status");
  const confirmed = document.getElementById("role-review-confirm");
  const approve = document.getElementById("role-evidence-approve");
  const reject = document.getElementById("role-evidence-reject");
  const remove = document.getElementById("role-evidence-delete");
  const routing = document.getElementById("role-routing-enabled");
  const captureList = document.getElementById("role-capture-list");
  const captureStatus = document.getElementById("role-capture-status");
  const captureCancel = document.getElementById("role-capture-cancel");
  let selected = null;
  let busy = false;
  let routingLoaded = false;

  async function request(path, method = "GET", data = null) {
    const headers = { Accept: "application/json" };
    if (method !== "GET") headers["X-CSRF-Token"] = csrf;
    if (data !== null) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method, headers, ...(data !== null ? { body: JSON.stringify(data) } : {})
    });
    if (response.status === 204) return null;
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || `Request failed (${response.status}).`);
    return payload;
  }

  function controls() {
    const reviewable = selected && !["owner_approved", "owner_rejected"].includes(selected.status);
    approve.disabled = busy || !reviewable || !confirmed.checked;
    reject.disabled = busy || !reviewable || !confirmed.checked;
    remove.disabled = busy || !selected;
    document.getElementById("role-evidence-submit").disabled = busy;
    document.getElementById("role-evidence-refresh").disabled = busy;
    scope.disabled = busy;
    list.disabled = busy;
    routing.disabled = busy || !routingLoaded;
    document.getElementById("role-capture-start").disabled = busy;
    document.getElementById("role-capture-refresh").disabled = busy;
    captureList.disabled = busy;
    captureCancel.disabled = busy || !captureList.value ||
      !["queued", "running"].includes(captureList.selectedOptions[0]?.dataset.status);
  }

  async function perform(action) {
    if (busy) return;
    busy = true;
    controls();
    try {
      await action();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      busy = false;
      controls();
    }
  }

  function clearSelection() {
    selected = null;
    confirmed.checked = false;
    detail.textContent = "Select evidence to inspect it.";
  }

  async function refresh() {
    clearSelection();
    routingLoaded = false;
    const data = await request(`/api/ai/role-evidence?scope=${encodeURIComponent(scope.value)}`);
    list.replaceChildren(new Option("Select evidence", ""));
    for (const item of data.reviews) {
      list.add(new Option(`${item.submitted_at} — ${item.status} — ${item.id}`, item.id));
    }
    status.textContent = data.reviews.length ? "Select evidence to review." : "No evidence submitted.";
    const setting = await request(`/api/ai/role-routing?scope=${encodeURIComponent(scope.value)}`);
    routing.checked = setting.enabled;
    routingLoaded = true;
    await refreshCaptures();
  }

  async function refreshCaptures() {
    const data = await request(`/api/ai/role-captures?scope=${encodeURIComponent(scope.value)}`);
    captureList.replaceChildren(new Option("Select evaluation", ""));
    for (const item of data.captures) {
      const option = new Option(`${item.submitted_at} — ${item.status} — ${item.id}`, item.id);
      option.dataset.status = item.status;
      option.dataset.error = item.error || "";
      captureList.add(option);
    }
    captureStatus.textContent = data.captures.length ? "Select an evaluation for its status." : "No evaluations.";
  }

  routing.addEventListener("change", () => perform(async () => {
    const enabled = routing.checked;
    try {
      await request("/api/ai/role-routing", "PUT", { scope: scope.value, enabled });
      status.textContent = `Adaptive routing ${enabled ? "enabled" : "disabled"} for new work.`;
    } catch (error) {
      routing.checked = !enabled;
      throw error;
    }
  }));
  document.getElementById("role-capture-start").addEventListener("click", () => perform(async () => {
    let evaluation;
    try {
      evaluation = JSON.parse(document.getElementById("role-capture-json").value);
    } catch (error) {
      throw new Error("Enter valid evaluation JSON.");
    }
    await request("/api/ai/role-captures", "POST", {
      scope: scope.value, evaluation,
      confirm_copilot: document.getElementById("role-capture-consent").checked,
    });
    document.getElementById("role-capture-consent").checked = false;
    await refreshCaptures();
    captureStatus.textContent = "Evaluation queued. Refresh to see its status.";
  }));
  document.getElementById("role-capture-refresh").addEventListener("click", () => perform(refreshCaptures));
  captureList.addEventListener("change", () => {
    const option = captureList.selectedOptions[0];
    captureStatus.textContent = option?.dataset.error || option?.dataset.status || "Select an evaluation.";
    controls();
  });
  captureCancel.addEventListener("click", () => perform(async () => {
    await request(`/api/ai/role-captures/${encodeURIComponent(captureList.value)}`, "DELETE");
    await refreshCaptures();
    captureStatus.textContent = "Evaluation cancelled.";
  }));
  scope.addEventListener("change", () => perform(refresh));
  confirmed.addEventListener("change", controls);
  document.getElementById("role-evidence-refresh").addEventListener("click", () => perform(refresh));
  list.addEventListener("change", () => perform(async () => {
    clearSelection();
    if (!list.value) return;
    selected = await request(`/api/ai/role-evidence/${encodeURIComponent(list.value)}`);
    detail.textContent = JSON.stringify(selected, null, 2);
    status.textContent = "Inspect the complete evidence before deciding.";
  }));
  document.getElementById("role-evidence-submit").addEventListener("click", () => perform(async () => {
    let evidence;
    try {
      evidence = JSON.parse(input.value);
    } catch (error) {
      throw new Error("Enter valid evidence JSON.");
    }
    await request("/api/ai/role-evidence", "POST", {
      scope: scope.value, evidence,
      confirm_synthetic: document.getElementById("role-synthetic-confirm").checked,
      confirm_copilot: document.getElementById("role-copilot-confirm").checked,
    });
    input.value = "";
    document.getElementById("role-synthetic-confirm").checked = false;
    document.getElementById("role-copilot-confirm").checked = false;
    await refresh();
    status.textContent = "Evidence submitted. The owner has 24 hours to review it.";
  }));

  async function decide(approved) {
    if (!selected || !confirmed.checked) throw new Error("Inspect and confirm the evidence first.");
    await request(`/api/ai/role-evidence/${encodeURIComponent(selected.id)}/review`, "POST", {
      approved, fingerprint: selected.evidence_fingerprint, confirmed: true,
    });
    await refresh();
    status.textContent = approved ? "Evidence approved by the owner." : "Evidence rejected by the owner.";
  }
  approve.addEventListener("click", () => perform(() => decide(true)));
  reject.addEventListener("click", () => perform(() => decide(false)));
  remove.addEventListener("click", () => perform(async () => {
    if (!selected || !window.confirm("Delete this evidence and its review history?")) return;
    await request(`/api/ai/role-evidence/${encodeURIComponent(selected.id)}`, "DELETE");
    await refresh();
    status.textContent = "Evidence deleted.";
  }));

  controls();
  perform(refresh);
})();
