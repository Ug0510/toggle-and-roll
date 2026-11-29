"use strict";

const byId = (id) => document.getElementById(id);

function make(tag, content, className) {
  const element = document.createElement(tag);
  if (content !== undefined) element.textContent = content;
  if (className) element.className = className;
  return element;
}

const mascot = byId("mascot-switch");
const previewButtons = [...document.querySelectorAll("[data-switch]")];

function setPreview(enabled) {
  mascot.setAttribute("aria-checked", String(enabled));
  byId("preview-value").textContent = enabled ? "New checkout" : "Classic checkout";
  for (const button of previewButtons) {
    button.setAttribute("aria-pressed", String((button.dataset.switch === "on") === enabled));
  }
}

mascot.addEventListener("click", () => setPreview(mascot.getAttribute("aria-checked") !== "true"));
for (const button of previewButtons) {
  button.addEventListener("click", () => setPreview(button.dataset.switch === "on"));
}

const names = new Map();
const skillList = byId("skill-list");

function skillName(id) {
  if (names.has(id)) return names.get(id);
  const abbreviations = {sdk: "SDK", ab: "A/B"};
  return id.replace(/^flagsmith-/, "").split("-").map(
    word => abbreviations[word] || word.charAt(0).toUpperCase() + word.slice(1)
  ).join(" ");
}

function disclosure(title, className) {
  const details = make("details", undefined, className);
  details.append(make("summary", title));
  return details;
}

function textLink(label, url) {
  const link = make("a", label, "text-link");
  link.href = url;
  return link;
}

async function loadSkills() {
  try {
    const response = await fetch("/assets/catalog.json");
    if (!response.ok) throw new Error("Catalog unavailable.");
    const skills = await response.json();
    const rows = document.createDocumentFragment();
    for (const skill of skills) {
      names.set(skill.id, skill.name);
      const row = disclosure(skill.name, "skill");
      row.id = skill.id;
      const body = make("div", undefined, "skill-body");
      const use = make("p", undefined, "skill-use");
      use.append(make("strong", "Example. "), document.createTextNode(skill.use_case));
      const capabilities = make("p", undefined, "capabilities");
      capabilities.append(make("strong", "Capabilities. "), document.createTextNode(skill.capabilities.join(", ")));
      body.append(use, make("p", skill.summary), capabilities, textLink("Read skill instructions ↗", skill.documentation));
      row.append(body);
      rows.append(row);
    }
    skillList.replaceChildren(rows);
  } catch {
    const message = make("p", "The skill catalog could not be loaded. ");
    message.append(textLink("Read the playbooks ↗", "https://toggleandroll.udit-gupta.com/docs.html#contents"));
    skillList.replaceChildren(message);
  }
}

const fixture = byId("fixture");
const pilotTicket = byId("pilot-ticket");
const request = byId("request");
const form = byId("planner-form");
const output = byId("plan-output");
const announcement = byId("plan-announcement");
const state = byId("plan-state");
const presets = {
  checkout: {request: "Roll out the new checkout to 10% of signed-in users in staging", fixture: "missing-checkout"},
  conflict: {request: "Roll out the new checkout to 10% of signed-in users in staging.", fixture: "conflicting-checkout"},
  search: {request: "Change the search page size to 20 in staging", fixture: "checkout-and-search"},
  beta: {request: "Show checkout only to beta users in staging", fixture: "checkout-and-search"}
};
let currentTask = "search";
function sampleFixture() {
  if (currentTask === "conflict") return pilotTicket.value;
  return currentTask === "checkout" ? fixture.value : presets[currentTask].fixture;
}

function showProjectFact() {
  const facts = {
    search: "Search reads its page size from Flagsmith. It currently shows 10 results.",
    beta: "The app has a checkout switch and sends a trusted beta membership field for signed-in accounts.",
    "existing-checkout": "The app checks a checkout switch that already exists and is off. It identifies signed-in customers consistently.",
    "missing-checkout": "The app checks for a checkout switch. Its staging flag inventory confirms the switch is missing.",
    "conflicting-checkout": "The sample project's staging rule already enables the new checkout for pilot accounts. The rule has no recorded priority review.",
    "ready-checkout": "The sample project's checkout switch is off in staging. The app identifies signed-in customers and no competing rule is recorded."
  };
  byId("fixture-note").textContent = facts[currentTask] || facts[sampleFixture()];
}

function chooseTask(task, ticket) {
  currentTask = task;
  const preset = presets[task];
  if (task === "checkout") fixture.value = preset.fixture;
  if (task === "conflict") pilotTicket.value = ticket || preset.fixture;
  byId("flag-condition").hidden = task !== "checkout";
  byId("pilot-condition").hidden = task !== "conflict";
  request.value = preset.request;
  request.setCustomValidity("");
  for (const option of document.querySelectorAll("[data-preset]")) {
    option.setAttribute("aria-pressed", String(option.dataset.preset === task));
  }
  showProjectFact();
  runPlan();
}
let pendingRequest;

function listOf(items, format) {
  const list = make("ul");
  for (const item of items) {
    const li = make("li");
    li.append(format(item));
    list.append(li);
  }
  return list;
}

function orderedStep(step, index) {
  const li = make("li");
  const number = make("span", String(index + 1).padStart(2, "0"), "step-num");
  number.setAttribute("aria-hidden", "true");
  li.append(number, make("h4", skillName(step.skill_id)), make("p", step.reason));
  const inspection = disclosure("Evidence and checks");
  if (step.evidence.length) {
    inspection.append(make("p", "Repository evidence", "details-title"),
      listOf(step.evidence, item => {
        const text = make("span");
        text.append(make("code", item.source), document.createTextNode(" — " + item.observation));
        return text;
      }));
  }
  if (step.verification.length) {
    inspection.append(make("p", "Verification criteria", "details-title"),
      listOf(step.verification, item => document.createTextNode(item)));
  }
  li.append(inspection);
  return li;
}

function displayPlan(plan) {
  const fragment = document.createDocumentFragment();
  const count = plan.steps.length;
  const statuses = {
    planned: "Plan ready",
    needs_clarification: "Needs clarification",
    hold_recommended: "Hold recommended",
    unrelated: "Outside scope"
  };
  const status = statuses[plan.status] || "Router response";
  state.textContent = status;

  if (count) {
    const target = [plan.target.environment, plan.target.feature].filter(Boolean);
    const label = count === 1 ? "1 ordered step" : count + " ordered steps";
    fragment.append(make("p", [label, ...target].join(" · "), "plan-summary"));
    const ids = plan.steps.map(step => step.skill_id).join(",");
    const reasons = {
      "flagsmith-remote-configuration": "The app already reads this setting. Updating its value is enough.",
      "flagsmith-segmentation": "The switch exists. The remaining job is to decide which accounts qualify.",
      "flagsmith-percentage-rollout": "The switch is already in place. Only the rollout rule is needed.",
      "flagsmith-feature-flags,flagsmith-percentage-rollout": "The rollout needs a switch to act on. Create it first, then set the audience."
    };
    if (request.value.trim() === presets[currentTask].request && reasons[ids]) {
      fragment.append(make("p", reasons[ids], "plan-why"));
    }
    const steps = make("ol", undefined, "plan-steps");
    plan.steps.forEach((step, index) => steps.append(orderedStep(step, index)));
    fragment.append(steps);
  }
  if (plan.hold) {
    fragment.append(make("h4", "Pause the rollout.", "result-subhead"));
    fragment.append(make("p", plan.hold.reason, "plan-why"));
    fragment.append(make("p", plan.hold.question, "result-message"));
  } else if (plan.missing_facts.length) {
    fragment.append(make("h4", "The router needs more information.", "result-subhead"));
    const missing = listOf(plan.missing_facts, item => document.createTextNode(item.question || item.fact));
    missing.className = "missing-list";
    fragment.append(missing);
  } else if (!count) {
    fragment.append(make("p", "The router could not identify a supported Flagsmith change. Try a checkout rollout or search page size request.", "result-message"));
  }
  if (plan.skipped.length) {
    const skipped = disclosure("Skipped skills (" + plan.skipped.length + ")", "more-output");
    skipped.append(listOf(plan.skipped, step => {
      const text = make("span");
      text.append(make("strong", skillName(step.skill_id) + ". "), document.createTextNode(step.reason));
      return text;
    }));
    fragment.append(skipped);
  }
  const raw = disclosure("View router JSON", "more-output");
  raw.append(make("pre", JSON.stringify(plan, null, 2), "raw-plan"));
  fragment.append(raw);
  output.replaceChildren(fragment);
  announcement.textContent = status + ". " + (count === 1 ? "1 ordered step." : count + " ordered steps.");
  byId("jump-to-steps").textContent = count ? "View " + count + (count === 1 ? " suggested step ↓" : " suggested steps ↓") : "View planner response ↓";
}

function invalidate() {
  pendingRequest?.abort();
  pendingRequest = undefined;
  output.setAttribute("aria-busy", "false");
  state.textContent = "Request changed";
  byId("jump-to-steps").textContent = "View planner status ↓";
  output.replaceChildren(make("p", "Select Preview steps to see the plan for your edited request.", "result-message"));
  announcement.textContent = "Request changed. Build a new plan.";
}

async function runPlan() {
  pendingRequest?.abort();
  const controller = new AbortController();
  pendingRequest = controller;
  state.textContent = "Routing";
  byId("jump-to-steps").textContent = "View suggested steps ↓";
  output.setAttribute("aria-busy", "true");
  output.replaceChildren(make("p", "Reading the example repository and skill catalog…", "result-message"));
  announcement.textContent = "Building the release plan.";
  try {
    const response = await fetch("/api/plan", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({fixture: sampleFixture(), request: request.value.trim()}),
      signal: controller.signal
    });
    if (!response.ok) {
      const errorBody = await response.json().catch(() => ({}));
      throw new Error(errorBody.error || "The router is unavailable. Try building the plan again.");
    }
    const plan = await response.json();
    if (pendingRequest === controller) displayPlan(plan);
  } catch (error) {
    if (controller.signal.aborted) return;
    const message = error instanceof TypeError ? "The router could not be reached. Check your connection and try again." : error.message;
    output.replaceChildren(make("p", message, "result-message"));
    state.textContent = "Try again";
    announcement.textContent = message;
  } finally {
    if (pendingRequest === controller) {
      output.setAttribute("aria-busy", "false");
      pendingRequest = undefined;
    }
  }
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (!request.value.trim()) {
    request.setCustomValidity("Enter a release request.");
    request.reportValidity();
    return;
  }
  await runPlan();
  if (state.textContent !== "Request changed" && !pendingRequest && window.matchMedia("(max-width:760px)").matches) {
    const result = byId("review-steps");
    result.focus({preventScroll: true});
    result.scrollIntoView({block: "start"});
  }
});
request.addEventListener("input", () => {
  request.setCustomValidity("");
  invalidate();
});
for (const selector of [fixture, pilotTicket]) {
  selector.addEventListener("change", () => {
    if (selector === pilotTicket) {
      setExampleUrl(pilotTicket.value === "ready-checkout" ? "ready" : "conflict");
    }
    showProjectFact();
    if (request.value.trim()) runPlan();
    else invalidate();
  });
}
function setExampleUrl(example) {
  const url = new URL(location.href);
  url.searchParams.set("example", example);
  url.hash = "planner";
  history.replaceState(null, "", url);
}
for (const button of document.querySelectorAll("[data-preset]")) {
  button.addEventListener("click", () => {
    setExampleUrl(button.dataset.preset);
    chooseTask(button.dataset.preset);
  });
}

const copyButton = byId("copy-install");
let resetCopy;
copyButton.addEventListener("click", async () => {
  const code = byId("install-command");
  clearTimeout(resetCopy);
  try {
    await navigator.clipboard.writeText(code.textContent);
    copyButton.textContent = "Copied ✓";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(code);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    copyButton.textContent = "Selected · copy manually";
  }
  resetCopy = setTimeout(() => { copyButton.textContent = "Copy commands"; }, 3000);
});

loadSkills();
const initialTask = new URLSearchParams(location.search).get("example");
if (initialTask === "ready") chooseTask("conflict", "ready-checkout");
else chooseTask(Object.hasOwn(presets, initialTask) ? initialTask : "search");
