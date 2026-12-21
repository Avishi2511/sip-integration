"use strict";
// Connect UI: Connect, Progress and Connected screens. Keys live only in this page's memory:
// never in URLs, storage or logs. The run id goes in the URL hash so a refresh shows the same run.

const app = document.getElementById("app");
const PHASES = {
  1: "Vobiz: the way out for your agent's calls",
  2: "{partner}: register Vobiz, the number and the agent",
  3: "Vobiz: the way in for callers",
  4: "Check",
};

const state = {
  partner: new URLSearchParams(location.search).get("partner") || "vapi",
  info: null, // partner info from /partners
  vobizConsole: "",
  keys: { vobiz_auth_id: "", vobiz_auth_token: "", partner_keys: {} },
  validation: null,
  choices: { number: "", agent_id: "", direction: "both", region: "" },
  confirmMove: false,
  resumeConnection: null,
  saveKeys: false,
  run: null, // {id, connectionId, plan, partnerName, state, steps: {}, undo: {}, testCall}
  showApi: {},
  source: null,
};

// --- DOM helpers ------------------------------------------------------------------------

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "class") el.className = value;
    else if (value === true) el.setAttribute(key, "");
    else el.setAttribute(key, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function fill(template, values) {
  return template.replace(/\{(\w+)\}/g, (match, key) => values[key] ?? match);
}

function sideLabel(side) {
  if (side === "vobiz") return "Vobiz";
  if (side === "both") return "Both";
  return state.run?.partnerName || state.info?.name || "Partner";
}

function copyButton(text) {
  return h("button", {
    class: "link small",
    type: "button",
    onclick: () => navigator.clipboard?.writeText(text),
    "aria-label": `Copy ${text}`,
  }, "Copy");
}

async function api(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await response.text();
  const data = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const error = new Error(data?.message || `Request failed (${response.status})`);
    error.data = data || {};
    error.status = response.status;
    throw error;
  }
  return data;
}

function keysBody() {
  return { vobiz_auth_token: state.keys.vobiz_auth_token || null,
           partner_keys: hasPartnerKeys() ? state.keys.partner_keys : null };
}

function hasPartnerKeys() {
  return Object.values(state.keys.partner_keys).some((v) => v);
}

// Actions that need keys ask for them again when the server no longer holds them.
async function withKeys(action) {
  try {
    return await action(keysBody());
  } catch (error) {
    if (error.data?.code !== "keys_needed") throw error;
    const entered = await askForKeys();
    if (!entered) return null;
    return action(keysBody());
  }
}

function askForKeys() {
  return new Promise((resolve) => {
    const fields = state.info.key_fields.filter((f) => f.secret);
    const token = h("input", { type: "password", id: "rk-token", autocomplete: "off" });
    const inputs = fields.map((f) => [f, h("input", { type: "password", autocomplete: "off" })]);
    const dialog = h("dialog", {},
      h("h2", {}, "Re-enter your keys"),
      h("p", { class: "muted small" },
        "Your keys aren't held for this connection, so we need them again for this action."),
      h("label", { for: "rk-token" }, "Vobiz Auth Token"), token,
      inputs.map(([f, input]) => [h("label", {}, f.label), input]),
      h("div", { class: "actions" },
        h("button", { class: "primary", type: "button", onclick: () => {
          state.keys.vobiz_auth_token = token.value.trim();
          for (const [f, input] of inputs) state.keys.partner_keys[f.name] = input.value.trim();
          dialog.close(); dialog.remove(); resolve(true);
        } }, "Continue"),
        h("button", { type: "button", onclick: () => { dialog.close(); dialog.remove(); resolve(false); } },
          "Cancel")));
    document.body.append(dialog);
    dialog.showModal();
  });
}

function showError(error) {
  const box = document.getElementById("action-error");
  if (!box) return alert(error.message);
  box.replaceChildren(h("div", { class: "notice bad" }, error.message,
    error.data?.hint ? h("div", { class: "small" }, error.data.hint) : null));
}

// --- Connect screen ---------------------------------------------------------------------

function renderConnect() {
  const info = state.info;
  const secretFields = info.key_fields.filter((f) => !f.choices.length);
  const field = (id, label, type, value, onInput, help) => [
    h("label", { for: id }, label, help ? h("a", { class: "help", href: help, target: "_blank",
      rel: "noopener" }, "Where is this?") : null),
    h("input", { id, type, value, autocomplete: "off", spellcheck: "false",
      oninput: (e) => onInput(e.target.value.trim()), onblur: scheduleValidate }),
  ];
  app.replaceChildren(
    h("h1", {}, `Connect Vobiz to ${info.name}`),
    h("p", { class: "muted" },
      "Paste your keys, pick a number and an agent, then press Connect. We set up both sides ",
      "and show every step as it runs."),
    h("form", { class: "card", autocomplete: "off", onsubmit: (e) => e.preventDefault() },
      field("vobiz-id", "Vobiz Auth ID", "text", state.keys.vobiz_auth_id,
        (v) => { state.keys.vobiz_auth_id = v; }, state.vobizConsole),
      field("vobiz-token", "Vobiz Auth Token", "password", state.keys.vobiz_auth_token,
        (v) => { state.keys.vobiz_auth_token = v; }, state.vobizConsole),
      h("div", { id: "check-0.1", class: "check pending" }),
      secretFields.map((f) => field(`pk-${f.name}`, f.label, f.secret ? "password" : "text",
        state.keys.partner_keys[f.name] || "", (v) => { state.keys.partner_keys[f.name] = v; },
        f.help_url)),
      h("div", { id: "check-0.2", class: "check pending" })),
    h("div", { id: "pickers" }),
    h("div", { id: "action-error" }),
  );
  renderPickers();
}

let validateTimer = null;
function scheduleValidate() {
  clearTimeout(validateTimer);
  validateTimer = setTimeout(validate, 150);
}

async function validate() {
  const k = state.keys;
  if (!(k.vobiz_auth_id && k.vobiz_auth_token) && !hasPartnerKeys()) return;
  try {
    state.validation = await api("POST", "/connect/validate", {
      partner: state.partner,
      vobiz_auth_id: k.vobiz_auth_id,
      vobiz_auth_token: k.vobiz_auth_token,
      partner_keys: k.partner_keys,
      number: state.choices.number || null,
      direction: state.choices.direction,
    });
  } catch (error) {
    showError(error);
    return;
  }
  for (const key of ["0.1", "0.2"]) {
    const el = document.getElementById(`check-${key}`);
    const check = state.validation.checks[key];
    if (!el) continue;
    if (!check) { el.className = "check pending"; el.textContent = ""; continue; }
    el.className = `check ${check.ok ? "ok" : "bad"}`;
    el.replaceChildren(check.message, check.hint ? h("div", { class: "small" }, check.hint) : "",
      check.partner_message ? h("div", { class: "small mono" }, check.partner_message) : "");
  }
  renderPickers();
}

function renderPickers() {
  const box = document.getElementById("pickers");
  const v = state.validation;
  if (!box) return;
  if (!v || !v.checks["0.1"]?.ok || !v.checks["0.2"]?.ok) {
    box.replaceChildren();
    return;
  }
  const c = state.choices;
  if (!c.agent_id && v.agents.length) c.agent_id = v.agents[0].id;
  const regionField = state.info.key_fields.find((f) => f.choices.length);
  const onChange = (key, revalidate) => (e) => {
    c[key] = e.target.value;
    if (key === "region") state.keys.partner_keys.region = c.region;
    if (revalidate) validate(); else renderPickers();
  };
  const warnings = v.warnings || [];
  const inUse = warnings.find((w) => w.code === "number_in_use");
  const earlier = warnings.find((w) => w.code === "earlier_run");
  const preflight = v.checks["0.3"];
  const blocked = !c.number || !c.agent_id || (preflight && !preflight.ok) || (inUse && !state.confirmMove);

  box.replaceChildren(h("div", { class: "card" },
    h("label", { for: "number" }, "Number"),
    h("select", { id: "number", onchange: onChange("number", true) },
      h("option", { value: "" }, "Pick a number…"),
      v.numbers.map((n) => h("option", { value: n.number, selected: n.number === c.number },
        n.free ? n.number : `${n.number} — in use: ${n.route}`))),
    preflight ? h("div", { class: `check ${preflight.ok ? "ok" : "bad"}` }, preflight.message) : null,
    warnings.map((w) => h("div", { class: "notice warn" }, w.message,
      w.hint ? h("div", { class: "small" }, w.hint) : null,
      w.code === "number_in_use" ? h("label", { class: "check-row" },
        h("input", { type: "checkbox", checked: state.confirmMove,
          onchange: (e) => { state.confirmMove = e.target.checked; renderPickers(); } }),
        `Yes, move ${c.number} off ${w.route}.`) : null,
      w.code === "earlier_run" ? h("label", { class: "check-row" },
        h("input", { type: "checkbox", checked: state.resumeConnection === w.connection_id,
          onchange: (e) => { state.resumeConnection = e.target.checked ? w.connection_id : null; } }),
        "Resume it and reuse its objects.") : null)),
    h("label", { for: "agent" }, "Agent"),
    h("select", { id: "agent", onchange: onChange("agent_id") },
      v.agents.map((a) => h("option", { value: a.id, selected: a.id === c.agent_id }, a.name))),
    h("label", { for: "direction" }, "Calls"),
    h("select", { id: "direction", onchange: onChange("direction", true) },
      [["both", "Both: inbound and outbound"], ["inbound", "Inbound only"], ["outbound", "Outbound only"]]
        .map(([value, text]) => h("option", { value, selected: value === c.direction }, text))),
    regionField ? [h("label", { for: "region" }, regionField.label),
      h("select", { id: "region", onchange: onChange("region") },
        regionField.choices.map((r) => h("option", { value: r, selected: r === (c.region || regionField.choices[0]) },
          r.toUpperCase())))] : null,
    h("label", { class: "check-row" },
      h("input", { type: "checkbox", checked: state.saveKeys,
        onchange: (e) => { state.saveKeys = e.target.checked; } }),
      h("span", {}, "Save my keys (encrypted) for Disconnect and later changes. ",
        h("span", { class: "muted small" }, "Off by default: keys are dropped after the run."))),
    h("h2", {}, "What Connect will set up"),
    renderPreview(v.plan_preview),
    h("div", { class: "actions" },
      h("button", { class: "primary", type: "button", disabled: blocked, onclick: connect }, "Connect"))));
}

function renderPreview(preview) {
  const values = { partner: state.info.name, number: state.choices.number || "your number",
    agent: state.validation.agents.find((a) => a.id === state.choices.agent_id)?.name || "your agent" };
  const column = (side, title) => h("div", {}, h("strong", {}, title),
    h("ul", {}, preview.filter((p) => p.side === side).map((p) => h("li", {}, fill(p.title, values)))));
  return h("div", { class: "preview" }, column("vobiz", "On Vobiz"), column("partner", `On ${state.info.name}`));
}

async function connect() {
  const c = state.choices;
  const inUse = (state.validation.warnings || []).find((w) => w.code === "number_in_use");
  const agent = state.validation.agents.find((a) => a.id === c.agent_id);
  try {
    const created = await api("POST", "/connections", {
      partner: state.partner,
      vobiz_auth_id: state.keys.vobiz_auth_id,
      vobiz_auth_token: state.keys.vobiz_auth_token,
      partner_keys: state.keys.partner_keys,
      number: c.number,
      agent_id: c.agent_id,
      agent_name: agent?.name || "",
      direction: c.direction,
      region: c.region || null,
      save_keys: state.saveKeys,
      confirm_move_route: inUse && state.confirmMove ? inUse.route : null,
      resume_connection_id: state.resumeConnection,
    });
    location.hash = `run=${created.run_id}`;
    openRun(created.run_id);
  } catch (error) {
    showError(error);
  }
}

// --- Progress screen --------------------------------------------------------------------

function openRun(runId) {
  state.source?.close();
  state.run = { id: runId, plan: [], steps: {}, undo: {}, state: "running", testCall: null };
  const source = new EventSource(`/runs/${runId}/events`);
  state.source = source;
  source.onmessage = (message) => handleEvent(JSON.parse(message.data));
  source.onerror = () => {
    if (state.run?.state === "undone") source.close();
  };
}

function handleEvent(event) {
  const run = state.run;
  if (event.type === "run") {
    run.state = event.state;
    if (event.plan) {
      run.plan = event.plan;
      run.connectionId = event.connection_id;
      run.partnerName = event.partner_name;
    }
    if (event.state === "connected") return showConnected();
    if (event.state === "undoing") run.undo = {};
  } else if (event.type === "step") {
    run.steps[event.step] = event;
  } else if (event.type === "undo") {
    run.undo[event.step] = event;
  } else if (event.type === "test_call") {
    run.testCall = event;
    if (run.state === "connected") return renderTestCallStatus();
  }
  if (run.state !== "connected") renderProgress();
}

function currentStepKey() {
  const run = state.run;
  return run.plan.find((k) => ["running", "failed"].includes(run.steps[k]?.status))
    || run.plan.find((k) => !run.steps[k] || run.steps[k].status === "pending");
}

function renderProgress() {
  const run = state.run;
  if (!run.plan.length) return;
  const current = currentStepKey();
  const index = current ? run.plan.indexOf(current) + 1 : run.plan.length;
  const undoing = ["undoing", "undone"].includes(run.state)
    || (run.state === "failed" && Object.keys(run.undo).length);
  const rows = [];
  let phase = null;
  for (const key of run.plan) {
    const step = run.steps[key] || { step: key, status: "pending", title: key };
    const stepPhase = step.phase ?? Number(key[0]);
    if (stepPhase !== phase) {
      phase = stepPhase;
      rows.push(h("div", { class: "phase" }, fill(PHASES[phase], { partner: run.partnerName })));
    }
    rows.push(renderStep(step, key === current && run.state !== "connected" && !undoing));
  }
  app.replaceChildren(
    h("h1", {}, run.state === "undone" ? `Disconnected from ${run.partnerName || ""}`
      : `Connecting Vobiz to ${run.partnerName || ""}`),
    h("p", { class: "muted" }, run.state === "undone"
      ? "Every object this run created was removed, on both sides. Nothing else was touched."
      : undoing ? "Removing what this run created…" : `Step ${index} of ${run.plan.length}`),
    undoing ? renderUndo() : "",
    h("div", { class: "card" }, rows),
    h("div", { id: "action-error" }),
    h("div", { class: "actions" },
      run.state === "undone"
        ? h("button", { class: "primary", type: "button", onclick: startOver }, "Start again")
        : h("button", { class: "danger", type: "button", disabled: run.state === "undoing",
            onclick: () => undoRun("Cancel and undo") }, "Cancel and undo"),
      h("span", { class: "spacer" }),
      h("button", { type: "button", disabled: true }, "Test call (after 4.1)")),
  );
}

function renderStep(step, isCurrent) {
  const status = step.status;
  const failed = status === "failed";
  const classes = ["step", status, isCurrent && status !== "failed" ? "current" : ""].join(" ");
  const obj = step.object;
  const link = obj?.console_link
    ? h("a", { href: obj.console_link, target: "_blank", rel: "noopener", class: "small" },
        `Open in ${sideLabel(obj.side)}`)
    : h("span", { class: "side" }, sideLabel(step.side));
  const header = isCurrent || failed ? `${step.step} ${step.status_line}` : `${step.step} ${
    status === "done" ? step.status_line || step.title : step.title}`;

  const details = [];
  if ((status === "done" || status === "skipped") && (obj || step.note)) {
    details.push(h("div", { class: "detail muted" },
      obj ? `${obj.type}: ${obj.label}` : null,
      obj?.reused ? " · Found from an earlier run" : null,
      step.note ? (obj ? ` · ${step.note}` : step.note) : null));
  }
  if (isCurrent || failed) {
    details.push(h("div", { class: "detail" }, h("strong", {}, "Why? "), step.why));
  }
  if (failed && step.error) details.push(renderError(step));
  if ((isCurrent || failed) && step.api) {
    const open = state.showApi[step.step];
    details.push(h("div", { class: "api" },
      h("button", { class: "link small", type: "button",
        onclick: () => { state.showApi[step.step] = !open; renderProgress(); } },
        open ? "Hide the API call" : "Show the API call"),
      open ? h("div", { class: "mono" }, `${step.api.method} ${step.api.path} → ${step.api.code ?? "no response"}`) : null));
  }
  return h("div", { class: classes },
    h("span", { class: "dot", "aria-hidden": "true" }),
    h("div", {}, h("div", { class: "title" }, header), details),
    isCurrent && status === "running" ? h("span", { class: "side" }, "Happening now") : link);
}

function renderConsoleAction(step) {
  // TCP/TLS partners: the Vobiz API can't set the URI's transport yet, so the user does it.
  const e = step.error;
  return h("div", { class: "detail" },
    h("div", { class: "notice warn" }, h("strong", {}, "One manual step in the Vobiz Console"),
      h("div", { class: "small" }, e.message),
      h("ol", { class: "small" },
        h("li", {}, "Open the forwarding address ", h("code", {}, e.sip_uri), " in the Vobiz Console."),
        h("li", {}, "Set Transport to ", h("code", {}, e.transport), " ", copyButton(e.transport), " and save."),
        h("li", {}, "Come back and continue."))),
    h("div", { class: "actions" },
      h("a", { href: e.console_link, target: "_blank", rel: "noopener" }, "Open in Vobiz Console"),
      h("button", { class: "primary", type: "button", onclick: () => retry({}) }, "Check again"),
      h("button", { type: "button", onclick: () => retry({ transport_confirmed: true }) },
        `I've set it to ${e.transport}, continue`),
      h("button", { class: "danger", type: "button", onclick: () => undoRun("Undo everything") },
        "Undo everything")));
}

function renderError(step) {
  const e = step.error;
  if (e.code === "transport_needs_console") return renderConsoleAction(step);
  return h("div", { class: "detail" },
    h("div", { class: "notice bad" }, h("strong", {}, e.message),
      e.partner_message ? h("div", { class: "small mono" }, `${sideLabel(step.side)} said: ${e.partner_message}`) : null,
      e.hint ? h("div", { class: "small" }, `Fix: ${e.hint}`) : null,
      e.details ? h("table", { class: "diff" },
        h("tr", {}, h("th", {}, "Value"), h("th", {}, "Expected"), h("th", {}, "Found"), h("th", {}, "")),
        e.details.map((d) => h("tr", {}, h("td", {}, `${sideLabel(d.side)}: ${d.field}`),
          h("td", { class: "mono" }, d.expected), h("td", { class: "mono" }, d.actual),
          h("td", {}, h("button", { class: "link small", type: "button",
            onclick: () => retry({ from_step: d.fix_step }) }, `Re-run ${d.fix_step}`))))) : null),
    h("div", { class: "actions" },
      e.code === "number_in_use"
        ? h("button", { class: "primary", type: "button",
            onclick: () => retry({ confirm_move_route: e.route }) },
            "Move it and retry")
        : h("button", { class: "primary", type: "button", onclick: () => retry({}) }, "Retry this step"),
      h("button", { class: "danger", type: "button", onclick: () => undoRun("Undo everything") },
        "Undo everything")));
}

function renderUndo() {
  const items = Object.values(state.run.undo);
  if (!items.length) return "";
  return h("div", { class: "card" }, items.map((u) => h("div", { class: `step ${u.status === "running" ? "current" : u.status}` },
    h("span", { class: "dot", "aria-hidden": "true" }),
    h("div", {}, h("div", { class: "title" }, u.status_line),
      u.error ? h("div", { class: "notice bad" }, u.error.message,
        u.error.hint ? h("div", { class: "small" }, u.error.hint) : null) : null),
    h("span", { class: "side" }, sideLabel(u.side)))),
    state.run.state === "failed" ? h("div", { class: "actions" },
      h("button", { class: "primary", type: "button", onclick: () => retry({}) }, "Retry removal")) : null);
}

async function retry(extra) {
  try {
    await withKeys((keys) => api("POST", `/runs/${state.run.id}/retry`, { ...keys, ...extra }));
  } catch (error) {
    showError(error);
  }
}

async function undoRun(label) {
  if (!confirm(`${label}? This removes only the objects this run created, on both sides.`)) return;
  try {
    await withKeys((keys) => api("POST", `/runs/${state.run.id}/undo`, keys));
  } catch (error) {
    showError(error);
  }
}

function startOver() {
  state.source?.close();
  state.run = null;
  history.replaceState(null, "", location.pathname + location.search);
  renderConnect();
}

// --- Connected screen -------------------------------------------------------------------

async function showConnected() {
  let summary;
  try {
    summary = await api("GET", `/connections/${state.run.connectionId}`);
  } catch (error) {
    app.replaceChildren(h("div", { class: "notice bad" }, error.message));
    return;
  }
  state.summary = summary;
  const card = (side, title) => h("div", { class: "card" }, h("h2", {}, title),
    h("ul", { class: "objects" }, summary.objects[side].map((o) => h("li", {},
      h("div", {}, h("div", {}, o.type), h("div", { class: "muted small" }, o.label)),
      h("div", { class: "id" }, h("code", {}, o.id), copyButton(o.id),
        o.console_link ? h("a", { href: o.console_link, target: "_blank", rel: "noopener", class: "small" }, "Open") : null)))));
  app.replaceChildren(
    h("h1", {}, `Connected: ${summary.number} ↔ ${summary.agent_name || summary.agent_id}`),
    h("p", { class: "muted" }, `Vobiz and ${summary.partner_name} match on both sides.`),
    h("div", { class: "card paths" }, h("h2", {}, "Call paths"), summary.call_paths.map((p) => h("p", {}, p))),
    card("vobiz", "On Vobiz"),
    card("partner", `On ${summary.partner_name}`),
    h("div", { id: "test-call-status" }),
    h("div", { id: "action-error" }),
    h("div", { class: "actions" },
      h("button", { class: "primary", type: "button", onclick: openTestCall }, "Test call"),
      h("button", { type: "button", onclick: downloadSummary }, "Download summary (JSON)"),
      h("span", { class: "spacer" }),
      h("button", { class: "danger", type: "button", onclick: confirmDisconnect }, "Disconnect")),
  );
  renderTestCallStatus();
}

function renderTestCallStatus() {
  const box = document.getElementById("test-call-status");
  const t = state.run?.testCall;
  if (!box || !t) return;
  const tone = { done: "ok", failed: "bad" }[t.status] || "warn";
  box.replaceChildren(h("div", { class: `notice ${tone}` },
    h("strong", {}, t.status === "done" && !t.result?.hangup_cause ? "Test call placed. " : ""), t.status_line,
    t.error ? h("div", { class: "small" }, t.error.message, " ", t.error.hint || "") : null,
    t.status === "running" ? h("div", { class: "small muted" }, t.why) : null));
}

function openTestCall() {
  const direction = state.summary.direction;
  const directions = direction === "both" ? ["outbound", "inbound"] : [direction];
  let chosen = directions[0];
  const number = h("input", { type: "tel", id: "tc-number", placeholder: "+14155550100" });
  const confirmBox = h("input", { type: "checkbox", id: "tc-confirm" });
  const body = h("div", {});
  const renderBody = () => body.replaceChildren(...(chosen === "outbound"
    ? [h("label", { for: "tc-number" }, "Your phone number"), number,
       h("label", { class: "check-row" }, confirmBox,
         "Call this number now. It's billed to your Vobiz balance at normal rates.")]
    : [h("p", {}, `When you press Start, call ${state.summary.number} from your phone. We'll watch for the call.`)]));
  const dialog = h("dialog", {},
    h("h2", {}, "Test call"),
    h("p", { class: "muted small" }, "Only a real call proves audio flows both ways."),
    directions.length > 1 ? h("select", { onchange: (e) => { chosen = e.target.value; renderBody(); } },
      h("option", { value: "outbound" }, "The agent calls me"),
      h("option", { value: "inbound" }, "I call the agent")) : null,
    body,
    h("div", { id: "tc-error" }),
    h("div", { class: "actions" },
      h("button", { class: "primary", type: "button", onclick: async () => {
        const payload = chosen === "outbound"
          ? { direction: chosen, to_number: number.value.trim(), confirm: confirmBox.checked }
          : { direction: chosen };
        try {
          const result = await withKeys((keys) => api("POST",
            `/connections/${state.run.connectionId}/test-call`, { ...keys, ...payload }));
          if (result?.status === "failed") {
            document.getElementById("tc-error").replaceChildren(h("div", { class: "notice bad" },
              result.error.message, h("div", { class: "small" }, result.error.hint)));
            return;
          }
          dialog.close(); dialog.remove();
        } catch (error) {
          document.getElementById("tc-error").replaceChildren(h("div", { class: "notice bad" }, error.message));
        }
      } }, "Start"),
      h("button", { type: "button", onclick: () => { dialog.close(); dialog.remove(); } }, "Cancel")));
  renderBody();
  document.body.append(dialog);
  dialog.showModal();
}

function downloadSummary() {
  const blob = new Blob([JSON.stringify(state.summary, null, 2)], { type: "application/json" });
  const link = h("a", { href: URL.createObjectURL(blob), download: `vobiz-connect-${state.summary.connection_id}.json` });
  link.click();
  URL.revokeObjectURL(link.href);
}

function confirmDisconnect() {
  const s = state.summary;
  const list = (side, title) => [h("strong", {}, title),
    h("ul", { class: "small" }, s.objects[side].map((o) => h("li", {}, `${o.type}: ${o.label} (${o.id})`)))];
  const dialog = h("dialog", {},
    h("h2", {}, "Disconnect?"),
    h("p", { class: "small" }, "This removes these objects, which this flow created. Nothing else is touched."),
    list("vobiz", "On Vobiz"), list("partner", `On ${s.partner_name}`),
    h("div", { class: "actions" },
      h("button", { class: "danger", type: "button", onclick: async () => {
        dialog.close(); dialog.remove();
        try {
          const done = await withKeys((keys) => api("DELETE", `/connections/${s.connection_id}`, keys));
          if (done) { state.run.state = "undoing"; renderProgress(); }
        } catch (error) {
          showError(error);
        }
      } }, "Disconnect"),
      h("button", { type: "button", onclick: () => { dialog.close(); dialog.remove(); } }, "Cancel")));
  document.body.append(dialog);
  dialog.showModal();
}

// --- Start ------------------------------------------------------------------------------

async function start() {
  const data = await api("GET", "/partners");
  state.vobizConsole = data.vobiz_console;
  state.info = data.partners.find((p) => p.key === state.partner);
  if (!state.info) {
    app.replaceChildren(h("div", { class: "notice bad" }, `${state.partner} isn't supported yet.`));
    return;
  }
  const runId = new URLSearchParams(location.hash.slice(1)).get("run");
  if (runId) openRun(runId); else renderConnect();
}

start().catch((error) => app.replaceChildren(h("div", { class: "notice bad" }, error.message)));
