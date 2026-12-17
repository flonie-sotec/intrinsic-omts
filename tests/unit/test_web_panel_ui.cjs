"use strict";

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const staticDir = path.resolve(__dirname, "../../tools/hmi/static");
const script = readFileSync(path.join(staticDir, "app.js"), "utf8");
const html = readFileSync(path.join(staticDir, "index.html"), "utf8");

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const settle = async () => {
  for (let i = 0; i < 5; i++) await tick();
};

// Controls are parsed from the shipped markup so tests observe the real IDs.
function gridButtons(id) {
  const grid = html.match(new RegExp(`<div id="${id}"[^>]*>([\\s\\S]*?)</div>`));
  const markup = grid?.[1] ?? "";
  return [...markup.matchAll(/<button\b([^>]*)>([^<]*)<\/button>/g)].map((match) => {
    const [, attrs, label] = match;
    const dataset = {};
    for (const attr of attrs.matchAll(/data-([\w-]+)="([^"]*)"/g)) {
      dataset[attr[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = attr[2];
    }
    return { dataset, label: label.trim(), disabled: /\bdisabled\b/.test(attrs) };
  });
}

const PANEL_PROCESSES = [
  ...gridButtons("tending-actions"),
  ...gridButtons("cell-actions"),
];
const PANEL_SPEEDS = gridButtons("speeds");
const ALL_PROCESS_IDS = PANEL_PROCESSES.map((button) => button.dataset.processId);

function panel(baseURI = "http://panel.invalid/") {
  const elements = new Map();
  const timers = new Map();
  let nextTimerId = 0;

  function makeElement(id, spec = {}) {
    const attributes = new Map();
    const listeners = new Map();
    return {
      id,
      disabled: spec.disabled ?? (id === "stop" || id === "clear-faults"),
      hidden: spec.hidden ?? id === "panel-logo",
      textContent: spec.text ?? "",
      dataset: spec.dataset ?? {},
      parentElement: spec.parentElement,
      addEventListener: (event, listener, options) => listeners.set(event, options?.once
        ? () => { listeners.delete(event); listener(); }
        : listener),
      dispatch: (event) => listeners.get(event)?.(),
      click() {
        if (!this.disabled) listeners.get("click")?.();
      },
      querySelectorAll: (selector) => (spec.children ?? {})[selector] ?? [],
      getAttribute: (name) => attributes.get(name),
      setAttribute: (name, value) => attributes.set(name, value),
    };
  }

  const processButtons = PANEL_PROCESSES.map((spec, index) =>
    makeElement(`process-${index}`, {
      dataset: spec.dataset,
      text: spec.label,
      disabled: spec.disabled,
      parentElement: makeElement(`process-tooltip-${index}`),
    }));
  const speedButtons = PANEL_SPEEDS.map((spec, index) =>
    makeElement(`speed-${index}`, {
      dataset: spec.dataset,
      text: spec.label,
      disabled: spec.disabled,
    }));
  const processButtonMap = new Map(
    processButtons.map((button) => [button.dataset.processId, button]));
  const speedButtonMap = new Map(
    speedButtons.map((button) => [Number(button.dataset.percent), button]));
  const containers = {
    actions: { "button[data-process-id]": processButtons },
    speeds: { "button[data-percent]": speedButtons },
  };

  const context = vm.createContext({
    document: {
      baseURI,
      getElementById(id) {
        if (!elements.has(id)) {
          elements.set(id, makeElement(id, { children: containers[id] }));
        }
        return elements.get(id);
      },
    },
    URL,
    AbortSignal,
    window: {
      confirm() { throw new Error("Fault clearing must not open a confirmation dialog"); },
    },
    // Leave the initial polls unresolved; tests explicitly drive readback.
    fetch: () => new Promise(() => {}),
    setTimeout(callback, delay) {
      const id = ++nextTimerId;
      timers.set(id, { callback, delay });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
  });
  vm.runInContext(script, context);

  function element(id) {
    if (!elements.has(id)) elements.set(id, makeElement(id));
    return elements.get(id);
  }

  return {
    context,
    baseURI,
    run: (code) => vm.runInContext(code, context),
    stop: element("stop"),
    faults: element("clear-faults"),
    element,
    processButton: (processId) => processButtonMap.get(processId),
    processButtons,
    speedButton: (percent) => speedButtonMap.get(percent),
    speedButtons,
    // Fire every pending timer with this exact delay once; state poll (1000ms)
    // and catalog poll (5000ms) timers are left alone unless requested. Each
    // timer is removed before its callback runs.
    runTimers(delay) {
      for (const [id, timer] of [...timers]) {
        if (timer.delay !== delay) continue;
        timers.delete(id);
        timer.callback();
      }
    },
  };
}

function observation(operation, errors = {}, extra = {}) {
  return { operation, errors, speed_percent: null, icon_status: null, ...extra };
}

function operation(state, extra = {}) {
  return { name: "observed-run", state, done: false, ...extra };
}

const okJson = (data) => ({ ok: true, json: async () => data });

// Strip the panel's ingress prefix the same way the UI's relative URLs do.
function apiRoute(ui, url) {
  const pathname = typeof url === "string" ? url : url.pathname;
  const base = new URL(ui.baseURI).pathname.replace(/\/+$/, "");
  return base && pathname.startsWith(base + "/")
    ? pathname.slice(base.length)
    : pathname;
}

// Serve `observed` for /api/state and `processIds` for /api/processes;
// command endpoints default to {} unless a producer in `commands` returns a
// response or a promise of one.
function mockApi(ui, observed, commands = {}, processIds = ALL_PROCESS_IDS) {
  ui.context.fetch = (url, options) => {
    const route = apiRoute(ui, url);
    if (route === "/api/state") return Promise.resolve(okJson(observed));
    const produce = commands[route] ??
      (route === "/api/processes"
        ? () => okJson({ process_ids: processIds })
        : () => okJson({}));
    return Promise.resolve().then(() => produce(url, options));
  };
}

test("panel controls start disabled in the HTML before JavaScript runs", () => {
  const stop = html.match(/<button\b[^>]*\bid="stop"[^>]*>/)?.[0];
  assert.ok(stop);
  assert.match(stop, /\bdisabled\b/);

  const faults = html.match(/<button\b[^>]*\bid="clear-faults"[^>]*>/)?.[0];
  assert.ok(faults);
  assert.match(faults, /\bdisabled\b/);

  assert.deepEqual(
    PANEL_PROCESSES.map((button) => button.dataset.processId),
    [
      "ai.intrinsic.omts.machine_tending",
      "ai.intrinsic.omts.open_cnc_door",
      "ai.intrinsic.omts.close_cnc_door",
      "ai.intrinsic.omts.open_vise",
      "ai.intrinsic.omts.close_vise",
      "ai.intrinsic.omts.open_gripper",
      "ai.intrinsic.omts.close_gripper",
    ],
  );
  assert.deepEqual(
    PANEL_SPEEDS.map((button) => button.dataset.percent),
    ["10", "25", "50", "75", "100"],
  );
  for (const button of [...PANEL_PROCESSES, ...PANEL_SPEEDS]) {
    assert.equal(button.disabled, true, button.dataset.processId ?? button.dataset.percent);
  }
});

test("optional SVG logo loads from the panel base and replaces the title", () => {
  const baseURI = "http://panel.invalid/ext/services/hmi/";
  const ui = panel(baseURI);
  const logo = ui.element("panel-logo");
  assert.equal(logo.src, `${baseURI}logo.svg`);
  assert.equal(logo.hidden, true);
  assert.equal(ui.element("panel-title").hidden, false);
  logo.dispatch("load");
  assert.equal(logo.hidden, false);
  assert.equal(ui.element("panel-title").hidden, true);
});

test("optional logo falls back to PNG and leaves the title if neither loads", () => {
  const baseURI = "http://panel.invalid/ext/services/hmi/";
  const pngUi = panel(baseURI);
  const pngLogo = pngUi.element("panel-logo");
  pngLogo.dispatch("error");
  assert.equal(pngLogo.src, `${baseURI}logo.png`);
  assert.equal(pngLogo.hidden, true);
  assert.equal(pngUi.element("panel-title").hidden, false);
  pngLogo.dispatch("load");
  assert.equal(pngLogo.hidden, false);
  assert.equal(pngUi.element("panel-title").hidden, true);

  const missingUi = panel(baseURI);
  const missingLogo = missingUi.element("panel-logo");
  missingLogo.dispatch("error");
  assert.equal(missingLogo.src, `${baseURI}logo.png`);
  missingLogo.dispatch("error");
  assert.equal(missingLogo.hidden, true);
  assert.equal(missingUi.element("panel-title").hidden, false);
});

test("Stop requires a known stoppable operation and no pending start/stop", () => {
  const ui = panel();
  const cases = [
    ["initial state", null, false],
    ["idle", observation(null), false],
    ["Executive unavailable", observation(null, { executive: "Unavailable" }), false],
    ["failed read with retained operation", observation(operation("RUNNING"), { executive: "Unavailable" }), false],
    ["missing operation", observation(undefined), false],
    ["missing state", observation(operation(undefined)), false],
    ["unspecified state", observation(operation("UNSPECIFIED")), false],
    ["future state", observation(operation("FUTURE_STATE")), false],
    ["cancelling", observation(operation("CANCELING")), false],
    ["missing name", observation(operation("RUNNING", { name: "" })), false],
    ["missing completion flag", observation(operation("RUNNING", { done: undefined })), false],
    ["invalid completion flag", observation(operation("RUNNING", { done: null })), false],
    ["completed active state", observation(operation("RUNNING", { done: true })), false],
    ...["SUCCEEDED", "FAILED", "CANCELED"].map((state) => [
      `terminal ${state}`, observation(operation(state, { done: true })), false,
    ]),
    ...["ACCEPTED", "PREPARING", "RUNNING", "SUSPENDING", "SUSPENDED"].map((state) => [
      `stoppable ${state}`, observation(operation(state)), true,
    ]),
    ["externally started, unconfigured tree", observation(operation("RUNNING", {
      name: "operations/external-run", process_id: null, tree_name: "unconfigured_tree",
    })), true],
    ["ICON unavailable", observation(operation("RUNNING"), { icon: "Unavailable" }), true],
  ];
  for (const group of [null, "execute", "stop"]) {
    for (const [label, state, enabled] of cases) {
      ui.context.observed = state;
      ui.context.group = group;
      ui.run(`
        state = observed;
        busy.clear();
        if (group) busy.add(group);
        pendingStart = group === "execute" ? "ai.intrinsic.omts.machine_tending" : null;
        render();
      `);
      assert.equal(ui.stop.disabled, group !== null || !enabled, `${label}, busy=${group}`);
    }
  }
});

test("failed polling disables Stop until a successful stoppable readback", async () => {
  const ui = panel();
  ui.context.observed = observation(operation("RUNNING"));
  ui.run("state = observed; render();");
  assert.equal(ui.stop.disabled, false);

  for (const fetch of [
    async () => { throw new Error("Network unavailable"); },
    async () => ({ ok: true, json: async () => { throw new SyntaxError("Unexpected end of JSON input"); } }),
    async () => ({ ok: false, status: 503, json: async () => ({ error: "Unavailable" }) }),
    async () => ({ ok: true, json: async () => observation(null, { executive: "Unavailable" }) }),
  ]) {
    ui.context.fetch = fetch;
    await ui.run("currentPoll = null; poll();");
    assert.equal(ui.stop.disabled, true);

    ui.context.fetch = async () => ({ ok: true, json: async () => observation(operation("RUNNING")) });
    await ui.run("poll();");
    assert.equal(ui.stop.disabled, false);
  }
});

test("start and stop stay disabled through their post-command readback", { timeout: 1000 }, async () => {
  for (const group of ["execute", "stop"]) {
    const ui = panel();
    ui.context.observed = observation(operation("RUNNING"));
    ui.run("state = observed; currentPoll = null; render();");
    assert.equal(ui.stop.disabled, false);

    let acknowledge;
    let readback;
    let signalReadback;
    const readbackStarted = new Promise((resolve) => { signalReadback = resolve; });
    ui.context.fetch = (url) => new Promise((resolve) => {
      if (url.pathname === "/api/state") {
        readback = resolve;
        signalReadback();
      } else {
        acknowledge = resolve;
      }
    });
    const pending = group === "execute"
      ? ui.run('command("execute", "/api/execute", { process_id: "ai.intrinsic.omts.open_gripper" })')
      : ui.run('command("stop", "/api/stop", {})');
    assert.equal(ui.stop.disabled, true, `${group} request pending`);

    acknowledge({ ok: true, json: async () => ({}) });
    await readbackStarted;
    assert.equal(ui.stop.disabled, true, `${group} readback pending`);

    readback({ ok: true, json: async () => observation(operation("RUNNING")) });
    await pending;
    assert.equal(ui.stop.disabled, false, `${group} readback complete`);
  }
});

test("process buttons fail closed until the catalog installs them", async () => {
  const ui = panel();
  ui.context.observed = observation(null);
  ui.run("state = observed; render();");
  for (const button of ui.processButtons) {
    assert.equal(button.disabled, true);
  }

  mockApi(ui, observation(null));
  await ui.run("pollProcesses()");
  for (const button of ui.processButtons) {
    assert.equal(button.disabled, false);
  }

  // Removing one process explains only its disabled button.
  mockApi(ui, observation(null), {}, ALL_PROCESS_IDS.filter(
    (id) => id !== "ai.intrinsic.omts.open_gripper"));
  await ui.run("pollProcesses()");
  const missing = ui.processButton("ai.intrinsic.omts.open_gripper");
  const installed = ui.processButton("ai.intrinsic.omts.open_vise");
  assert.equal(missing.disabled, true);
  assert.equal(missing.parentElement.getAttribute("title"), "This process is not installed.");
  assert.equal(installed.disabled, false);
  assert.equal(installed.parentElement.getAttribute("title"), "");

  // An empty catalog explains every disabled action without a panel message.
  mockApi(ui, observation(null), {}, []);
  await ui.run("pollProcesses()");
  for (const button of ui.processButtons) {
    assert.equal(button.disabled, true);
    assert.equal(button.parentElement.getAttribute("title"), "This process is not installed.");
  }

  // An unavailable catalog disables previously available actions without
  // implying that their processes were uninstalled.
  for (const catalog of [
    () => okJson({ process_ids: "invalid" }),
    () => Promise.reject(new Error("catalog offline")),
  ]) {
    mockApi(ui, observation(null));
    await ui.run("pollProcesses()");
    assert.ok(ui.processButtons.every((button) => !button.disabled));

    mockApi(ui, observation(null), { "/api/processes": catalog });
    await ui.run("pollProcesses()");
    for (const button of ui.processButtons) {
      assert.equal(button.disabled, true);
      assert.equal(button.parentElement.getAttribute("title"), "");
    }
  }
});

test("process buttons require a startable executive state", async () => {
  const ui = panel();
  mockApi(ui, observation(null));
  await ui.run("pollProcesses()");

  ui.context.observed = observation(operation("RUNNING"));
  ui.run("state = observed; render();");
  for (const button of ui.processButtons) {
    assert.equal(button.disabled, true, "active operation");
  }

  ui.context.observed = observation(operation("SUCCEEDED", { done: true }));
  ui.run("state = observed; render();");
  for (const button of ui.processButtons) {
    assert.equal(button.disabled, false, "terminal operation");
  }

  ui.context.observed = observation(operation("RUNNING", { done: true }));
  ui.run("state = observed; render();");
  for (const button of ui.processButtons) {
    assert.equal(button.disabled, true, "done but not terminal");
  }

  ui.context.observed = observation(null, { executive: "Executive down" });
  ui.run("state = observed; render();");
  for (const button of ui.processButtons) {
    assert.equal(button.disabled, true, "executive unavailable");
  }
});

test("process button click posts the exact process_id", async () => {
  const ui = panel();
  const observed = observation(null);
  const requests = [];
  ui.context.fetch = (url, options) => {
    const route = apiRoute(ui, url);
    requests.push({
      route,
      method: options?.method ?? "GET",
      body: options?.body,
    });
    if (route === "/api/state") return Promise.resolve(okJson(observed));
    if (route === "/api/processes") {
      return Promise.resolve(okJson({ process_ids: ALL_PROCESS_IDS }));
    }
    return Promise.resolve(okJson({}));
  };
  ui.context.observed = observed;
  ui.run("state = observed; render();");
  await ui.run("pollProcesses()");

  const button = ui.processButton("ai.intrinsic.omts.open_gripper");
  assert.equal(button.disabled, false);
  button.click();
  await settle();

  const execute = requests.find((request) => request.route === "/api/execute");
  assert.ok(execute);
  assert.equal(execute.method, "POST");
  assert.deepEqual(JSON.parse(execute.body), {
    process_id: "ai.intrinsic.omts.open_gripper",
  });
});

test("observed and pending processes highlight and name their button", () => {
  const ui = panel();
  const observed = observation(operation("RUNNING", {
    process_id: "ai.intrinsic.omts.machine_tending",
    tree_name: "OMTS Machine Tending Master Cycle",
  }));
  ui.context.observed = observed;
  ui.run("state = observed; render();");
  assert.equal(
    ui.processButton("ai.intrinsic.omts.machine_tending")
      .getAttribute("aria-pressed"),
    "true",
  );
  assert.equal(
    ui.processButton("ai.intrinsic.omts.open_gripper")
      .getAttribute("aria-pressed"),
    "false",
  );
  assert.equal(ui.element("process-name").textContent, "Machine tending");
  assert.equal(ui.element("process-state").textContent, "RUNNING");

  ui.context.observed = observation(null);
  ui.run(`
    state = observed;
    pendingStart = "ai.intrinsic.omts.open_vise";
    render();
  `);
  assert.equal(
    ui.processButton("ai.intrinsic.omts.open_vise")
      .getAttribute("aria-pressed"),
    "true",
  );
  assert.equal(ui.element("process-name").textContent, "Open Vise");
  assert.equal(ui.element("process-state").textContent, "Starting");
});

test("ICON panel shows a shared upstream failure only once", () => {
  const ui = panel();
  const message = "UNAVAILABLE: no healthy upstream";
  ui.context.observed = observation(null, { icon: message, speed: message });
  ui.run("state = observed; render();");
  assert.equal(ui.element("icon-status").textContent, "Unavailable");
  assert.equal(ui.element("icon-errors").textContent, message);
  assert.equal(ui.speedButton(50).disabled, true);
  assert.equal(ui.faults.disabled, true);

  ui.context.observed = observation(null, {
    icon: message, speed: "Speed read timed out",
  });
  ui.run("state = observed; render();");
  assert.equal(ui.element("icon-errors").textContent, `${message}\nSpeed read timed out`);
});

test("speed and ICON readiness fail independently", () => {
  const ui = panel();
  const status = () => ({
    speedValue: ui.element("speed-value").textContent,
    iconStatus: ui.element("icon-status").textContent,
    iconErrors: ui.element("icon-errors").textContent,
    connection: ui.element("connection").textContent,
    speed50: ui.speedButton(50).disabled,
    faults: ui.faults.disabled,
  });

  ui.context.observed = observation(
    null, { icon: "ICON read failed" }, { speed_percent: 50 });
  ui.run("state = observed; render();");
  let current = status();
  assert.equal(current.speedValue, "50");
  assert.equal(current.speed50, false);
  assert.match(current.iconErrors, /ICON read failed/);
  assert.equal(current.iconStatus, "Unavailable");
  assert.equal(current.faults, true);
  assert.equal(current.connection, "Executive connected / ICON unavailable");

  ui.context.observed = observation(
    null, { speed: "Speed read failed" }, {
      speed_percent: null, icon_status: { state: "ENABLED" },
    });
  ui.run("state = observed; render();");
  current = status();
  assert.equal(current.speedValue, "--");
  assert.equal(current.speed50, true);
  assert.match(current.iconErrors, /Speed read failed/);
  assert.equal(current.iconStatus, "ENABLED");
  assert.equal(current.faults, false);
  assert.equal(current.connection, "Cell connected");

  ui.context.observed = observation(
    null, {}, { speed_percent: 50, icon_status: { state: "ENABLED" } });
  ui.run("state = observed; render();");
  current = status();
  assert.equal(current.speedValue, "50");
  assert.equal(current.speed50, false);
  assert.equal(current.faults, false);
  assert.equal(current.connection, "Cell connected");
});

test("panel requests stay under the ingress prefix", async () => {
  const ui = panel("http://panel.invalid/ext/services/hmi/");
  const requests = [];
  ui.context.fetch = (url, options) => {
    const route = apiRoute(ui, url);
    requests.push({
      path: url.pathname,
      method: options?.method ?? "GET",
      body: options?.body,
    });
    if (route === "/api/state") {
      return Promise.resolve(okJson(observation(
        null, {}, { speed_percent: 50, icon_status: { state: "ENABLED" } })));
    }
    if (route === "/api/processes") {
      return Promise.resolve(okJson({ process_ids: ALL_PROCESS_IDS }));
    }
    if (route === "/api/speed") return Promise.resolve(okJson({ speed_percent: 50 }));
    return Promise.resolve(okJson({}));
  };

  await ui.run("pollProcesses()");
  await ui.run("currentPoll = null; poll();");

  assert.ok(requests.some(
    (request) => request.path === "/ext/services/hmi/api/processes"));
  assert.ok(requests.some(
    (request) => request.path === "/ext/services/hmi/api/state"));
  assert.equal(ui.processButtons.length, 7);
  assert.equal(ui.speedButtons.length, 5);
  assert.equal(ui.processButton("ai.intrinsic.omts.open_gripper").disabled, false);
  assert.equal(ui.speedButton(50).disabled, false);
  assert.equal(ui.faults.disabled, false);

  ui.processButton("ai.intrinsic.omts.open_gripper").click();
  await settle();
  assert.ok(requests.some((request) =>
    request.path === "/ext/services/hmi/api/execute" &&
    request.method === "POST" &&
    JSON.parse(request.body).process_id === "ai.intrinsic.omts.open_gripper"));

  ui.speedButton(50).click();
  await settle();
  assert.ok(requests.some((request) =>
    request.path === "/ext/services/hmi/api/speed" &&
    JSON.parse(request.body).percent === 50));

  ui.faults.click();
  await settle();
  assert.ok(requests.some((request) =>
    request.path === "/ext/services/hmi/api/clear-faults" &&
    request.method === "POST"));
});

test("Clear faults stays disabled until an icon status state is observed", () => {
  const ui = panel();
  const cases = [
    ["no state", null, true],
    ["idle without icon status", observation(null), true],
    ["icon read failure", observation(null, { icon: "ICON read failed" }), true],
    ["missing icon status", observation(null, {}, { icon_status: null }), true],
    ["empty icon state", observation(null, {}, { icon_status: { state: "" } }), true],
    ["non-string icon state", observation(null, {}, { icon_status: { state: 3 } }), true],
    ["icon error with stale status", observation(
      null, { icon: "ICON read failed" }, { icon_status: { state: "ENABLED" } }), true],
    ["executive failure with icon status", observation(
      null, { executive: "Executive down" }, { icon_status: { state: "FAULTED" } }), false],
    ["catalog failure with icon status", observation(
      null, {}, { icon_status: { state: "ENABLED" } }), false],
  ];
  for (const [label, observed, disabled] of cases) {
    ui.context.observed = observed;
    ui.run("state = observed; busy.clear(); render();");
    assert.equal(ui.faults.disabled, disabled, label);
  }
});

test("one fault clear at a time; explicit retry after completion", async () => {
  const ui = panel();
  const observed = observation(
    null, {}, { icon_status: { state: "FAULTED", fault_reason: "Joint 2 fault" } });
  mockApi(ui, observed);
  ui.context.observed = observed;
  ui.run("currentPoll = null; state = observed; render();");
  assert.equal(ui.faults.disabled, false);

  const requests = [];
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  ui.context.fetch = (url) => {
    const route = apiRoute(ui, url);
    requests.push(route);
    if (route === "/api/clear-faults") return gate;
    return Promise.resolve(okJson(observed));
  };

  ui.faults.click();
  await settle();
  assert.equal(
    requests.filter((route) => route === "/api/clear-faults").length, 1);
  assert.equal(ui.faults.disabled, true, "disabled while request pending");

  ui.faults.click();
  await settle();
  assert.equal(
    requests.filter((route) => route === "/api/clear-faults").length, 1,
    "no repeat while pending");

  release(okJson({}));
  await settle();
  assert.equal(ui.element("icon-message").textContent, "Done.");
  assert.equal(ui.faults.disabled, false, "re-enabled after readback");

  ui.faults.click();
  await settle();
  assert.equal(
    requests.filter((route) => route === "/api/clear-faults").length, 2,
    "explicit retry attempts a new request");
});

test("fault clear failure is visible; explicit retry can succeed", async () => {
  const ui = panel();
  const observed = observation(
    null, {}, { icon_status: { state: "FAULTED", fault_reason: "Joint 2 fault" } });
  let attempts = 0;
  mockApi(ui, observed, {
    "/api/clear-faults": () => {
      attempts++;
      return attempts === 1
        ? Promise.reject(new Error("ICON connection failed"))
        : okJson({});
    },
  });
  ui.context.observed = observed;
  ui.run("currentPoll = null; state = observed; render();");

  await ui.run('command("faults", "/api/clear-faults", {});');
  assert.equal(attempts, 1, "no automatic retry");
  assert.equal(ui.element("icon-message").textContent, "Failed.");
  assert.match(ui.element("icon-errors").textContent, /ICON connection failed/);
  assert.match(ui.element("icon-errors").textContent, /Joint 2 fault/);
  assert.equal(ui.faults.disabled, false, "re-enabled for explicit retry");

  await ui.run('command("faults", "/api/clear-faults", {});');
  assert.equal(attempts, 2);
  assert.equal(ui.element("icon-message").textContent, "Done.");
});

test("icon status shows raw state with Unknown fallbacks and persistent fault reason", () => {
  const ui = panel();
  const status = () => ui.element("icon-status").textContent;
  const errors = () => ui.element("icon-errors").textContent;
  const show = (value) => {
    ui.context.observed = value;
    ui.run("state = observed; render();");
  };

  show(null);
  assert.equal(status(), "Unknown");

  show(observation(null));
  assert.equal(status(), "Unknown");

  show(observation(null, { icon: "ICON read failed" }));
  assert.equal(status(), "Unavailable");

  show(observation(null, {}, { icon_status: { state: "ENABLED" } }));
  assert.equal(status(), "ENABLED");

  show(observation(null, {}, {
    icon_status: { state: "FAULTED", fault_reason: "Joint 2 fault" },
  }));
  assert.equal(status(), "FAULTED");
  assert.equal(errors(), "Joint 2 fault");
});

test("icon commands confirm Done, keep persistent errors, and expire feedback after 3s", async () => {
  for (const [group, path, body, result] of [
    ["faults", "/api/clear-faults", {}, {}],
    ["speed", "/api/speed", { percent: 50 }, { speed_percent: 50 }],
  ]) {
    const ui = panel();
    const observed = observation(null, {}, {
      icon_status: { state: "FAULTED", fault_reason: "Joint 2 fault" },
    });
    let acknowledge;
    const gate = new Promise((resolve) => { acknowledge = resolve; });
    mockApi(ui, observed, { [path]: () => gate });
    ui.context.observed = observed;
    ui.context.group = group;
    ui.context.path = path;
    ui.context.body = body;
    ui.run("currentPoll = null; state = observed; render();");

    const pending = ui.run("command(group, path, body);");
    assert.equal(ui.element("icon-message").textContent, "Sending...", `${group} pending`);
    assert.equal(ui.element("icon-errors").textContent, "Joint 2 fault", `${group} pending errors`);

    acknowledge(okJson(result));
    await pending;
    assert.equal(ui.element("icon-message").textContent, "Done.", `${group} success`);
    assert.equal(ui.element("icon-errors").textContent, "Joint 2 fault", `${group} success errors`);

    ui.runTimers(3000);
    assert.equal(ui.element("icon-message").textContent, "", `${group} expired message`);
    assert.equal(ui.element("icon-errors").textContent, "Joint 2 fault", `${group} persistent reason remains`);
    assert.equal(ui.element("icon-status").textContent, "FAULTED", `${group} status remains`);
  }
});

test("icon request failures show Failed with the raw error, then expire", async () => {
  for (const [group, path, body] of [
    ["faults", "/api/clear-faults", {}],
    ["speed", "/api/speed", { percent: 50 }],
  ]) {
    const ui = panel();
    const observed = observation(null, { icon: "ICON read failed" });
    mockApi(ui, observed, {
      [path]: () => Promise.reject(new Error("ICON connection failed")),
    });
    ui.context.observed = observed;
    ui.context.group = group;
    ui.context.path = path;
    ui.context.body = body;
    ui.run("currentPoll = null; state = observed; render();");

    await ui.run("command(group, path, body);");
    assert.equal(ui.element("icon-message").textContent, "Failed.", `${group} failure`);
    assert.match(ui.element("icon-errors").textContent, /ICON connection failed/, `${group} raw error`);
    assert.match(ui.element("icon-errors").textContent, /ICON read failed/, `${group} persistent error`);

    ui.runTimers(3000);
    assert.equal(ui.element("icon-message").textContent, "", `${group} expired message`);
    assert.equal(ui.element("icon-errors").textContent, "ICON read failed", `${group} persistent error remains`);
  }
});

test("speed mismatch reports brief values with Failed, then expires", async () => {
  const ui = panel();
  mockApi(ui, observation(null), { "/api/speed": () => okJson({ speed_percent: 42 }) });
  ui.run("currentPoll = null;");

  await ui.run('command("speed", "/api/speed", { percent: 50 });');
  assert.equal(ui.element("icon-message").textContent, "Failed.");
  assert.equal(ui.element("icon-errors").textContent, "Reported 42%; requested 50%.");

  ui.runTimers(3000);
  assert.equal(ui.element("icon-message").textContent, "");
  assert.equal(ui.element("icon-errors").textContent, "");
});

test("speed response without a finite reading fails", async () => {
  for (const result of [{}, { speed_percent: "fifty" }, { speed_percent: null }]) {
    const ui = panel();
    mockApi(ui, observation(null), { "/api/speed": () => okJson(result) });
    ui.run("currentPoll = null;");

    await ui.run('command("speed", "/api/speed", { percent: 50 });');
    assert.equal(ui.element("icon-message").textContent, "Failed.");
    assert.match(
      ui.element("icon-errors").textContent,
      /lacked a finite speed_percent; requested 50%\./,
    );
  }
});

test("an older icon feedback timer cannot erase a newer notice", async () => {
  const ui = panel();
  const observed = observation(null);
  let acknowledge;
  const gate = new Promise((resolve) => { acknowledge = resolve; });
  let attempts = 0;
  mockApi(ui, observed, {
    "/api/clear-faults": () => (++attempts === 1 ? okJson({}) : gate),
  });
  ui.context.observed = observed;
  ui.run("currentPoll = null; state = observed; render();");

  await ui.run('command("faults", "/api/clear-faults", {});');
  assert.equal(ui.element("icon-message").textContent, "Done.");

  const second = ui.run('command("faults", "/api/clear-faults", {});');
  assert.equal(ui.element("icon-message").textContent, "Sending...");

  ui.runTimers(3000);
  assert.equal(ui.element("icon-message").textContent, "Sending...", "stale timer must not clear the pending notice");

  acknowledge(okJson({}));
  await second;
  assert.equal(ui.element("icon-message").textContent, "Done.");
  ui.runTimers(3000);
  assert.equal(ui.element("icon-message").textContent, "");
});

test("icon feedback expiry leaves process feedback and icon status intact", async () => {
  const ui = panel();
  const observed = observation(operation("RUNNING"), {}, {
    icon_status: { state: "ENABLED" },
  });
  mockApi(ui, observed);
  ui.context.observed = observed;
  ui.run("currentPoll = null; state = observed; render();");

  await ui.run('command("stop", "/api/stop", {}, "Stop request handled. Check observed state.");');
  assert.equal(
    ui.element("process-message").textContent,
    "Stop request handled. Check observed state.");

  await ui.run('command("faults", "/api/clear-faults", {});');
  assert.equal(ui.element("icon-message").textContent, "Done.");

  ui.runTimers(3000);
  assert.equal(ui.element("icon-message").textContent, "");
  assert.equal(
    ui.element("process-message").textContent,
    "Stop request handled. Check observed state.");
  assert.equal(ui.element("icon-status").textContent, "ENABLED");
});
