"use strict";

const byId = (id) => document.getElementById(id);
const actionButtons = new Map();
const speedButtons = new Map();
const busy = new Set();
const feedback = {};
const stoppableStates = new Set(["ACCEPTED", "PREPARING", "RUNNING", "SUSPENDING", "SUSPENDED"]);
const terminalStates = new Set(["SUCCEEDED", "FAILED", "CANCELED"]);
let state = null;
let installedProcesses = null;
let pendingStart = null;
let pollTimer = null;
let currentPoll = null;

async function request(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  const url = new URL(path.replace(/^\//, ""), document.baseURI);
  const response = await fetch(url, {
    ...options,
    cache: "no-store",
    signal: AbortSignal.timeout(35000),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function setText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function setAttribute(element, name, value) {
  if (element.getAttribute(name) !== value) element.setAttribute(name, value);
}

function setDisabled(button, disabled) {
  if (button.disabled !== disabled) button.disabled = disabled;
}

function renderFeedback(panel, errors) {
  const notice = feedback[panel];
  const messages = new Set([notice?.error, ...errors].filter(Boolean));
  setText(byId(`${panel}-message`), [notice?.message, notice?.confirmation].filter(Boolean).join(" "));
  setText(byId(`${panel}-errors`), [...messages].join("\n"));
}

function render() {
  const errors = state?.errors || {};
  const executiveReady = state !== null && !errors.executive;
  const iconReady = state !== null && !errors.icon;
  const speedReady = state !== null && !errors.speed && Number.isFinite(state.speed_percent);
  const operation = executiveReady ? state.operation ?? null : null;
  const loaded = operation !== null;
  const active = loaded && !operation.done;
  const stoppable = operation?.done === false &&
    typeof operation.name === "string" && operation.name.length > 0 &&
    stoppableStates.has(operation.state);
  const canStart = executiveReady &&
    (operation === null ||
      (operation.done === true && terminalStates.has(operation.state))) &&
    !busy.has("execute") && !busy.has("stop");
  // Use the same pending action for the heading and the button highlight.
  const requestedAction = active ? null : pendingStart;
  const requestedLabel = actionButtons.get(requestedAction)?.textContent;
  const highlightedAction = requestedAction ?? (active ? operation.process_id : null);

  for (const [processId, button] of actionButtons) {
    const installed = installedProcesses?.has(processId);
    setDisabled(button, !(canStart && installed));
    setAttribute(button.parentElement, "title", installed === false
      ? "This process is not installed." : "");
    setAttribute(button, "aria-pressed", String(highlightedAction === processId));
  }
  for (const [percent, button] of speedButtons) {
    setDisabled(button, !speedReady || busy.has("speed"));
    setAttribute(button, "aria-pressed", String(
      speedReady && Math.abs(state.speed_percent - percent) < 0.01
    ));
  }
  setText(byId("speed-value"), speedReady
    ? Number(state.speed_percent.toFixed(1)).toString() : "--");
  setText(byId("icon-status"), iconReady
    ? state.icon_status?.state || "Unknown"
    : state === null ? "Unknown" : "Unavailable");
  setText(byId("process-state"), requestedLabel || operation?.state === "PREPARING" ? "Starting"
    : state === null ? "Awaiting state"
    : !executiveReady ? "State unavailable"
    : operation ? (operation.state === "CANCELING" ? "Cancelling..." : operation.state) : "Idle");
  const name = requestedLabel || (operation
    ? actionButtons.get(operation.process_id)?.textContent || operation.tree_name || `Operation ${operation.name}`
    : executiveReady ? "No process loaded" : "No process observed");
  setText(byId("process-name"), name);
  setAttribute(byId("process-name"), "title", name);
  setText(byId("process-detail"), requestedLabel ? "" : operation?.error || operation?.diagnostics || "");

  const online = executiveReady && iconReady;
  setText(byId("connection"), state === null ? "Connecting to cell..." : online ? "Cell connected"
    : executiveReady ? "Executive connected / ICON unavailable"
    : iconReady ? "ICON connected / Executive unavailable" : "Cell unavailable");
  setAttribute(byId("connection"), "class", state === null ? "connection" : `connection ${online ? "online" : "offline"}`);
  // An outstanding start is not evidence of a stoppable operation.
  setDisabled(byId("stop"), !stoppable || busy.has("execute") || busy.has("stop"));
  const iconState = state?.icon_status?.state;
  const faultsReady = iconReady &&
    typeof iconState === "string" && iconState.length > 0;
  setDisabled(byId("clear-faults"), !faultsReady || busy.has("faults"));
  const processError = errors.executive || feedback.process?.error ||
    (!requestedLabel && (operation?.state === "FAILED" || operation?.error));
  const band = processError ? "error"
    : requestedLabel ? "idle"
    : operation?.state === "RUNNING" ? "running"
    : operation?.state === "SUCCEEDED" ? "success" : "idle";
  setAttribute(byId("process-panel"), "data-band", band);
  renderFeedback("process", [errors.executive]);
  renderFeedback("icon", [errors.icon, errors.speed, state?.icon_status?.fault_reason]);
}

function poll() {
  clearTimeout(pollTimer);
  if (currentPoll) return currentPoll;
  currentPoll = (async () => {
    try {
      state = await request("/api/state");
    } catch (error) {
      state = {
        operation: null, speed_percent: null, icon_status: null,
        errors: { executive: error.message, icon: "State request failed." },
      };
    } finally {
      render();
      currentPoll = null;
      pollTimer = setTimeout(poll, 1000);
    }
  })();
  return currentPoll;
}

async function pollProcesses() {
  try {
    const { process_ids: ids } = await request("/api/processes");
    installedProcesses = Array.isArray(ids) && ids.every((id) => typeof id === "string" && id)
      ? new Set(ids) : null;
  } catch {
    installedProcesses = null;
  } finally {
    render();
    setTimeout(pollProcesses, 5000);
  }
}

async function refresh() {
  // An existing poll may have observed state before the mutation.
  if (currentPoll) await currentPoll;
  await poll();
}

async function command(group, path, body, message = "") {
  if (busy.has(group)) return;
  busy.add(group);
  if (group === "execute") pendingStart = body.process_id;
  const panel = group === "speed" || group === "faults" ? "icon" : "process";
  const notice = { message: group === "execute" ? "" : panel === "icon" ? "Sending..." : "Sending request..." };
  feedback[panel] = notice;
  render();
  try {
    const result = await request(path, body);
    if (group === "speed") {
      const reported = result.speed_percent;
      if (Number.isFinite(reported) && Math.abs(reported - body.percent) < 0.01) {
        notice.message = "Done.";
      } else {
        notice.message = "Failed.";
        notice.error = Number.isFinite(reported)
          ? `Reported ${Number(reported.toFixed(2))}%; requested ${body.percent}%.`
          : `Speed response lacked a finite speed_percent; requested ${body.percent}%.`;
      }
    } else {
      notice.message = panel === "icon" ? "Done." : message;
    }
  } catch (error) {
    if (panel === "icon") {
      notice.message = "Failed.";
      notice.error = error.message;
    } else {
      notice.error = error.message;
      notice.message = "Request failed. Check observed state before retrying.";
    }
  } finally {
    if (panel === "icon") {
      setTimeout(() => {
        if (feedback[panel] !== notice) return;
        delete feedback[panel];
        render();
      }, 3000);
    }
    render();
    // Keep duplicate clicks blocked until a post-command observation completes.
    await refresh();
    if (group === "execute") pendingStart = null;
    busy.delete(group);
    render();
  }
}

byId("stop").addEventListener("click", () => command(
  "stop", "/api/stop", {}, "Stop request handled. Check observed state."
));

byId("clear-faults").addEventListener("click", () => command(
  "faults", "/api/clear-faults", {}
));

function initialize() {
  const logo = byId("panel-logo");
  logo.addEventListener("load", () => {
    byId("panel-title").hidden = true;
    logo.hidden = false;
  });
  logo.addEventListener("error", () => {
    logo.src = new URL("logo.png", document.baseURI).href;
  }, { once: true });
  logo.src = new URL("logo.svg", document.baseURI).href;

  for (const button of byId("actions").querySelectorAll("button[data-process-id]")) {
    const processId = button.dataset.processId;
    button.addEventListener("click", () => command(
      "execute", "/api/execute", { process_id: processId }
    ));
    actionButtons.set(processId, button);
  }
  for (const button of byId("speeds").querySelectorAll("button[data-percent]")) {
    const percent = Number(button.dataset.percent);
    button.addEventListener("click", () => command("speed", "/api/speed", { percent }));
    speedButtons.set(percent, button);
  }
  pollProcesses();
  poll();
}

initialize();
