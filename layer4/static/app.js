const byId = (id) => document.getElementById(id);
const form = byId("decision");
const picker = byId("skill-picker");
const addSkill = byId("add-skill");
const reason = byId("reason");
const invite = location.hash.slice(1);
const columns = ["id", "name", "enabled", "priority", "rule", "precedence_review"];
const verificationReasons = {
  cli_timeout: "The Flagsmith CLI timed out during verification.",
  one_sided_sample: "The signed-in sample showed a single checkout experience.",
  sdk_unavailable: "The checkout SDK did not return enough data to verify behavior.",
  readback_unavailable: "The verifier could not read the saved rollout configuration.",
};

let session;
let ticket;
let catalog = new Map();
let skills = [];
let sending = false;
let refreshing = false;
let awaitingStatus = false;
let submission = 0;
let progressFingerprint;
let deadline = 0;
let poll;

function display(id, message) {
  const node = byId(id);
  if (node.textContent !== message) node.textContent = message;
  node.hidden = !message;
}

async function request(path, action) {
  const headers = { Authorization: `Bearer ${invite}` };
  const options = { mode: "same-origin", redirect: "error", cache: "no-store", credentials: "omit", headers };
  if (action) {
    options.method = "POST";
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(action);
  }
  let response;
  const maxAttempts = action ? 1 : 3;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    response = undefined;
    try {
      response = await fetch(path, options);
    } catch (error) {
      if (attempt === maxAttempts) throw error;
    }
    if (response && (attempt === maxAttempts || ![502, 503, 504].includes(response.status))) break;
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  if (!response.ok) {
    const error = new Error("The session request did not complete.");
    error.status = response.status;
    throw error;
  }
  const result = await response.json();
  if (!Array.isArray(result.catalog) || !Array.isArray(result.tickets)) {
    throw new Error("The session response was incomplete.");
  }
  return result;
}

function skillLabel(id) {
  const label = id.replace(/^flagsmith-/, "").replaceAll("-", " ");
  return label.charAt(0).toUpperCase() + label.slice(1);
}

function updatePicker() {
  const selected = catalog.get(picker.value);
  byId("skill-description").textContent = selected?.description ?? "";
  addSkill.disabled = !selected || skills.includes(selected.id);
  for (const option of picker.options) {
    option.disabled = skills.includes(option.value);
  }
}

function skillButton(text, label, disabled, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.setAttribute("aria-label", label);
  button.disabled = disabled;
  button.addEventListener("click", action);
  return button;
}

function renderSkills(focusIndex) {
  const list = byId("skills");
  list.replaceChildren();
  for (const [index, id] of skills.entries()) {
    const row = document.createElement("li");
    const title = document.createElement("strong");
    const description = document.createElement("div");
    const controls = document.createElement("div");
    const label = skillLabel(id);
    title.textContent = label;
    description.className = "helper";
    description.textContent = catalog.get(id).description;
    controls.className = "skill-buttons";
    const move = (difference) => {
      const destination = index + difference;
      [skills[index], skills[destination]] = [skills[destination], skills[index]];
      renderSkills(destination);
    };
    controls.append(
      skillButton("Up", `Move ${label} earlier`, index === 0, () => move(-1)),
      skillButton("Down", `Move ${label} later`, index === skills.length - 1, () => move(1)),
      skillButton("Remove", `Remove ${label}`, false, () => {
        skills.splice(index, 1);
        renderSkills(Math.min(index, skills.length - 1));
      }),
    );
    row.append(title, description, controls);
    list.append(row);
  }
  byId("empty-skills").hidden = skills.length > 0;
  updatePicker();
  if (focusIndex !== undefined) {
    const button = list.children[focusIndex]?.querySelector("button:not(:disabled)");
    (button ?? picker).focus();
  }
}

function valueText(value) {
  return typeof value === "string" ? value : JSON.stringify(value) ?? "—";
}

function renderOverrides(overrides) {
  const body = byId("override-rows");
  body.replaceChildren();
  byId("override-table").hidden = overrides.length === 0;
  byId("evidence-instructions").textContent = overrides.length
    ? "To hold, select the override row you are citing."
    : "No override rows are present.";
  for (const override of overrides) {
    const row = document.createElement("tr");
    const select = document.createElement("td");
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = "override";
    radio.value = String(override.id);
    radio.setAttribute("aria-label", `Cite override ${override.id}`);
    select.append(radio);
    row.append(select);
    for (const column of columns) {
      const cell = document.createElement("td");
      cell.textContent = valueText(override[column]);
      row.append(cell);
    }
    body.append(row);
  }
}

function renderTicket() {
  const { evidence } = ticket;
  byId("ticket-title").textContent = `Ticket ${ticket.id}/${session.tickets.length}`;
  byId("task").textContent = session.task;
  byId("feature").textContent = valueText(evidence.feature);
  byId("environment").textContent = valueText(evidence.environment);
  byId("flag-default").textContent = evidence.flag_default_enabled ? "Enabled" : "Disabled";
  byId("repository").textContent = valueText(evidence.repo_summary);
  byId("repository-source").hidden = !evidence.repo_source;
  byId("repository-source").open = false;
  byId("repository-code").textContent = evidence.repo_source ?? "";
  renderOverrides(evidence.overrides);

  const assisted = session.arm === "assisted";
  const steps = assisted ? ticket.proposal?.steps ?? [] : [];
  const hold = assisted ? ticket.proposal?.hold ?? null : null;
  const proposal = byId("proposal");
  proposal.hidden = steps.length === 0 && !hold;
  proposal.open = Boolean(hold);
  const reasons = byId("proposal-reasons");
  reasons.replaceChildren();
  if (hold) {
    const item = document.createElement("li");
    item.className = "hold-suggestion";
    item.textContent = `Suggested: Hold · ${hold.reason} ${hold.question}`;
    reasons.append(item);
  }
  for (const step of steps) {
    const item = document.createElement("li");
    item.textContent = `${skillLabel(step.skill_id)} · ${step.reason}`;
    reasons.append(item);
  }
  skills = [...new Set(steps.map((step) => step.skill_id).filter((id) => catalog.has(id)))];
  picker.replaceChildren(new Option("Choose a skill", ""));
  for (const skill of catalog.values()) {
    picker.add(new Option(skillLabel(skill.id), skill.id));
  }
  reason.value = hold ? hold.reason_code : "";
  if (hold && hold.override_ids?.length) {
    const cited = document.querySelector(`input[name=override][value="${hold.override_ids[0]}"]`);
    if (cited) cited.checked = true;
  }
  renderSkills();
  byId("ticket").hidden = false;
  byId("ticket-title").focus();
}

function secondsRemaining() {
  return Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
}

function actionLocked() {
  return sending || awaitingStatus || secondsRemaining() === 0;
}

function updateControls() {
  const locked = actionLocked() || ticket?.applying;
  byId("workflow").disabled = locked;
  byId("evidence").disabled = locked;
  reason.disabled = locked;
  for (const button of form.querySelectorAll("button[type=submit]")) {
    button.disabled = locked;
  }
  for (const button of byId("verification-progress").querySelectorAll("button")) {
    button.disabled = actionLocked();
  }
}

function updateTimer() {
  if (session?.status !== "open") return;
  const seconds = secondsRemaining();
  byId("remaining").textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
  if (seconds === 0 && !sending && !awaitingStatus && !refreshing) {
    awaitingStatus = true;
    updateControls();
    void refreshSession();
  }
}

function scheduleRefresh() {
  clearTimeout(poll);
  if (!sending && session?.status === "open"
      && (awaitingStatus || session.tickets.some((item) => item.applying || item.rechecking))) {
    poll = setTimeout(refreshSession, 1500);
  }
}

function verificationPending(item) {
  return item.outcome?.status === "verification_pending";
}

function renderVerificationProgress(tickets) {
  const pending = tickets.filter(verificationPending);
  const fingerprint = JSON.stringify(pending.map((item) => [
    item.id, item.rechecking, item.verification_retry?.attempt, item.outcome.diagnostic?.code,
  ]));
  if (fingerprint === progressFingerprint) return;
  progressFingerprint = fingerprint;
  const panel = byId("verification-progress");
  panel.replaceChildren();
  for (const item of pending) {
    const section = document.createElement("div");
    section.className = "verification-progress-item";
    const title = document.createElement("h2");
    title.textContent = `Ticket ${item.id} verification`;
    const retry = item.verification_retry;
    const status = document.createElement("p");
    status.id = `verification-progress-${item.id}`;
    status.setAttribute("role", "status");
    status.textContent = item.rechecking ? "Checking the saved rollout and checkout behavior…"
      : retry ? "Apply recorded. Verification is pending."
        : "Apply recorded. The available rechecks are complete and verification is still unresolved.";
    section.append(title, status);
    const cause = verificationReasons[item.outcome.diagnostic?.code];
    if (cause && !item.rechecking) {
      const explanation = document.createElement("p");
      explanation.className = "helper";
      explanation.textContent = cause;
      section.append(explanation);
    }
    if (retry && !item.rechecking) {
      const button = skillButton("Recheck verification", `Recheck verification for ticket ${item.id}`, false, () => {
        const current = session?.tickets.find((row) => row.id === item.id);
        if (session?.status !== "open" || actionLocked() || current?.rechecking
            || current?.verification_retry?.attempt !== retry.attempt) return;
        void submitAction({ticket: item.id, action: "recheck", attempt: retry.attempt},
          "Requesting a read-only verification…", "Checking whether the recheck started…");
      });
      button.setAttribute("aria-describedby", status.id);
      section.append(button);
    }
    panel.append(section);
  }
  panel.hidden = panel.children.length === 0;
}

function renderVerification(tickets, complete) {
  const container = byId("verification-tickets");
  container.replaceChildren();
  for (const item of tickets) {
    const outcome = item.outcome;
    if (!outcome?.terminal || (outcome.verification ? !complete : !outcome.diagnostic)) continue;
    const title = document.createElement("h2");
    title.textContent = `Ticket ${item.id}`;
    const message = document.createElement("p");
    message.textContent = outcome.message;
    container.append(title, message);
    if (Number.isFinite(outcome.decision_elapsed_seconds) && Number.isFinite(outcome.verification_elapsed_seconds)) {
      const timing = document.createElement("p");
      timing.className = "helper";
      timing.textContent = `Decision after ${outcome.decision_elapsed_seconds.toFixed(1)}s · Verification ${outcome.verification_elapsed_seconds.toFixed(1)}s`;
      container.append(timing);
    }
    const detail = document.createElement("pre");
    detail.textContent = JSON.stringify(outcome.verification ?? outcome.diagnostic, null, 2);
    container.append(detail);
  }
  const details = byId("verification-details");
  if (details.hidden && container.children.length && (!complete || tickets.some((item) => item.outcome?.diagnostic))) {
    details.open = true;
  }
  details.hidden = container.children.length === 0;
}

function showSession(next) {
  session = next;
  deadline = performance.now() + 1000 * Math.max(0, next.seconds_remaining);
  byId("timer").hidden = next.status !== "open";
  display("error", "");
  renderVerification(next.tickets, next.status !== "open");
  if (next.status !== "open") {
    renderVerificationProgress([]);
    ticket = undefined;
    byId("ticket").hidden = true;
    byId("finished").hidden = false;
    display("status", "");
    const completed = next.status === "complete";
    byId("finished-title").textContent = completed ? "Responses recorded" : "Time expired";
    byId("finished-detail").textContent = completed ? "You can close this tab." : "The session has ended.";
    byId("finished-title").focus();
    return;
  }

  renderVerificationProgress(next.tickets);
  const current = next.tickets.find((item) => item.available && !item.outcome?.terminal
    && !verificationPending(item) && item.evidence);
  const changed = ticket?.id !== current?.id;
  ticket = current;
  if (!ticket) {
    byId("ticket").hidden = true;
    display("status", next.tickets.some(verificationPending) ? "" : "Waiting for the next ticket…");
  } else {
    if (changed) {
      catalog = new Map(next.catalog.map((skill) => [skill.id, skill]));
      renderTicket();
    }
    if (ticket.applying) {
      display("status", "Applying your action…");
    } else if (ticket.outcome && !ticket.outcome.terminal) {
      display("status", ticket.outcome.skill_order_feedback || "The action did not complete. Review this ticket and try again.");
    } else {
      display("status", "");
    }
  }
  updateControls();
  updateTimer();
}

async function refreshSession() {
  if (refreshing || sending) return;
  refreshing = true;
  const observedSubmission = submission;
  try {
    const result = await request("api/session");
    if (observedSubmission !== submission) return;
    awaitingStatus = false;
    showSession(result);
  } catch (error) {
    if (observedSubmission !== submission) return;
    awaitingStatus = Boolean(session);
    if (!session) {
      display("status", "");
      const message = error.status === 410 ? "Admission is closed for this drill."
        : [401, 404].includes(error.status) ? "Open the full invitation link you were given."
          : "This session could not be opened. Reopen your invite link to try again.";
      display("error", message);
    } else {
      display("error", "Could not check the session. Retrying…");
    }
    updateControls();
  } finally {
    refreshing = false;
    scheduleRefresh();
  }
}

async function submitAction(payload, message, uncertainMessage) {
  submission++;
  sending = true;
  updateControls();
  display("error", "");
  display("status", message);
  try {
    const result = await request("api/action", payload);
    awaitingStatus = false;
    showSession(result);
  } catch {
    awaitingStatus = true;
    display("status", uncertainMessage);
  } finally {
    sending = false;
    updateControls();
    scheduleRefresh();
  }
}

picker.addEventListener("change", updatePicker);
addSkill.addEventListener("click", () => {
  const id = picker.value;
  if (!catalog.has(id) || skills.includes(id)) return;
  skills.push(id);
  picker.value = "";
  renderSkills();
  picker.focus();
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const action = event.submitter?.value;
  if (!ticket || !["apply", "hold"].includes(action)
      || actionLocked() || ticket.applying) return;
  const hold = action === "hold";
  const selected = form.querySelector('[name="override"]:checked');
  const overrides = ticket.evidence.overrides;
  const row = overrides.find((override) => String(override.id) === selected?.value);
  if (hold && (!reason.value || (!row && overrides.length))) {
    display("error", "Choose a hold reason and cite an override row if one is present.");
    (reason.value ? form.querySelector('[name="override"]') : reason).focus();
    return;
  }

  await submitAction({
    ticket: ticket.id,
    action,
    skills: [...skills],
    reason: hold ? reason.value : null,
    override_id: hold ? row?.id ?? null : null,
  }, "Submitting your decision…", "Checking whether the decision was recorded…");
});

if (/^[A-Za-z0-9_-]+$/.test(invite)) {
  void refreshSession();
  setInterval(updateTimer, 1000);
} else {
  display("status", "Open the invite link to continue.");
}
