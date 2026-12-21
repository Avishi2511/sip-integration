"use strict";
// Connect UI: Connect, Progress and Connected screens. Keys live only in this page's memory:
// never in URLs, storage or logs. The run id goes in the URL hash so a refresh shows the same run.

const app = document.getElementById("app");
const hero = document.getElementById("hero");
const stage = document.getElementById("stage");
const PHASES = {
  1: "Vobiz: the way out for your agent's calls",
  2: "{partner}: register Vobiz, the number and the agent",
  3: "Vobiz: the way in for callers",
  4: "Check",
};

const state = {
  partner: new URLSearchParams(location.search).get("partner"), // null: show the dashboard
  partners: [], // every supported partner, from /partners
  info: null, // the chosen partner's info
  vobizConsole: "",
  keys: { vobiz_auth_id: "", vobiz_auth_token: "", partner_keys: {} },
  validation: null,
  choices: { number: "", agent_id: "", direction: "both", region: "" },
  confirmMove: false,
  resumeConnection: null,
  saveKeys: false,
  wizStep: 1, // Connect wizard: 1 keys, 2 number and agent, 3 review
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
  const button = h("button", {
    class: "copy",
    type: "button",
    onclick: async () => {
      try {
        await navigator.clipboard?.writeText(text);
        button.textContent = "Copied";
        button.classList.add("copied");
        setTimeout(() => { button.textContent = "Copy"; button.classList.remove("copied"); }, 1400);
      } catch { /* clipboard blocked: leave the label alone */ }
    },
    "aria-label": `Copy ${text}`,
  }, "Copy");
  return button;
}

// The three screens as a pill row: 0 Connect, 1 Progress, 2 Connected.
function stepper(active) {
  const labels = ["Keys and setup", "Connecting", "Live"];
  return h("ol", { class: "stepper", "aria-label": "Progress" }, labels.map((label, i) =>
    h("li", { class: i < active ? "done" : i === active ? "active" : "",
      "aria-current": i === active ? "step" : null },
      h("span", { class: "n" }, i < active ? "✓" : String(i + 1)), label)));
}

function cardHead(num, title, sub) {
  return [h("div", { class: "card-head" }, h("span", { class: "num" }, num), h("h2", {}, title)),
    sub ? h("p", { class: "card-sub" }, sub) : null];
}

function setCheck(el, ok, message, ...extra) {
  el.className = `check ${ok ? "ok" : "bad"}`;
  el.replaceChildren(h("span", { class: "ico", "aria-hidden": "true" }, ok ? "✓" : "✕"),
    h("div", {}, message, extra));
}

function setHero(eyebrow, title, lede, step, back = false) {
  hero.replaceChildren(...[
    h("div", { class: "hero-text" },
      back ? h("a", { class: "back-link", href: "/", onclick: (e) => { e.preventDefault(); goHome(); } },
        "← All platforms") : null,
      h("div", { class: "eyebrow" }, eyebrow), h("h1", {}, title), h("p", { class: "lede" }, lede)),
    step === null ? null : stepper(step)].filter(Boolean));
}

// --- Live map wiring --------------------------------------------------------------------

function chosenAgentName() {
  const agents = state.validation?.agents || [];
  return (agents.find((a) => a.id === state.choices.agent_id) || agents[0])?.name || "";
}

function refreshBlueprint() {
  if (state.run) return;
  const checks = state.validation?.checks || {};
  const verdict = (key) => (state.checking ? "checking" : checks[key] ? checks[key].ok : null);
  const c = state.choices;
  const keysOk = checks["0.1"]?.ok && checks["0.2"]?.ok;
  const agent = keysOk ? chosenAgentName() : "";
  const name = state.info.name;
  LiveMap.mount(stage);
  LiveMap.update({ mode: "blueprint", partner: name, number: c.number, agent, direction: c.direction,
    verified: { vobiz: verdict("0.1"), partner: verdict("0.2") } });
  const objects = Object.keys(LiveMap.CHIPS).filter((k) =>
    c.direction === "outbound" ? k !== "2.2" && k[0] !== "3"
      : c.direction === "inbound" ? k !== "2.1" && k[0] !== "1" : true).length;
  LiveMap.stats([["Pieces to build", String(objects)],
    ["Calls", { both: "In + out", inbound: "Inbound", outbound: "Outbound" }[c.direction]]]);
  if (state.checking) {
    LiveMap.caption({ kicker: "Verifying keys", title: `Checking your keys with Vobiz and ${name}…`,
      body: "Read-only calls: we list your numbers and agents. Nothing is created yet." });
  } else if (!keysOk) {
    LiveMap.caption({ kicker: "Blueprint",
      title: `This is the call path Connect will build between Vobiz and ${name}.`,
      body: "Dashed parts don't exist yet. Paste your keys and each side lights up once it's verified." });
  } else if (!c.number) {
    LiveMap.caption({ kicker: "Keys verified", tone: "ok", title: "Both accounts check out.",
      body: "Pick a number and an agent to fill in the two ends of the path." });
  } else {
    LiveMap.caption({ kicker: "Ready to build", tone: "ok", title: `${c.number} → ${agent}`,
      body: `Press Connect and watch all ${objects} pieces appear, in order, on both sides. `
        + "Undo removes everything Connect created, and nothing else." });
  }
}

function runStepStatuses() {
  const run = state.run;
  const out = {};
  for (const key of run.plan) {
    let status = run.steps[key]?.status || "pending";
    const u = run.undo[key];
    if (u) status = u.status === "running" ? "removing" : u.status === "failed" ? "failed" : "removed";
    else if (run.state === "undone") status = "removed"; // steps with nothing of their own to delete
    out[key] = status;
  }
  return out;
}

function runMode() {
  const run = state.run;
  const statuses = Object.values(runStepStatuses());
  if (run.state === "undone") return "removed";
  if (run.state === "undoing" || Object.keys(run.undo).length) return "undoing";
  if (run.state === "connected") return "live";
  if (statuses.includes("failed")) return "failed";
  if (run.steps["4.1"]?.status === "running") return "checking";
  return "building";
}

function clock(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

function refreshRunStats() {
  const run = state.run;
  if (!run?.plan.length) return;
  const statuses = runStepStatuses();
  const built = Object.keys(LiveMap.CHIPS).filter((k) => statuses[k] === "done" || statuses[k] === "skipped").length;
  const total = Object.keys(LiveMap.CHIPS).filter((k) => k in statuses).length;
  const finished = run.plan.filter((k) => ["done", "skipped"].includes(statuses[k])).length;
  const end = run.finishedAt || (["undone", "failed"].includes(run.state) ? run.stoppedAt ??= Date.now() : Date.now());
  LiveMap.stats([["Pieces built", `${built} / ${total}`], ["Steps", `${finished} / ${run.plan.length}`],
    ["Elapsed", clock(end - (run.startedAt || end))]]);
}

function runCaption() {
  const run = state.run;
  const mode = runMode();
  const s = state.summary;
  const partner = run.partnerName || state.info?.name || "the partner";
  const sideName = (side) => (side === "both" ? "Both sides" : side === "vobiz" ? "On Vobiz" : `On ${partner}`);
  if (mode === "removed") {
    return { kicker: "Removed", title: "Everything this run created is gone, on both sides.",
      body: "Nothing else in either account was touched." };
  }
  if (mode === "undoing") {
    const u = Object.values(run.undo).find((x) => x.status === "running") || Object.values(run.undo).at(-1);
    return { kicker: "Undoing", title: u?.status_line || "Removing what this run created…",
      body: "Only objects this run created are removed, newest first, so no caller reaches a half-removed path." };
  }
  if (mode === "live") {
    const t = run.testCall;
    const number = s?.number || state.choices.number;
    const agent = s?.agent_name || chosenAgentName() || "your agent";
    if (t) {
      const inbound = state.testDirection === "inbound";
      if (t.status === "failed") {
        return { kicker: "Test call", tone: "bad", title: t.status_line,
          body: t.error ? `${t.error.message} ${t.error.hint || ""}` : "" };
      }
      if (t.status === "running") {
        return { kicker: "Test call", title: t.status_line,
          body: inbound ? `Call ${number} from any phone. Vobiz takes the call and forwards it to ${agent}.`
            : `The call leaves ${partner} through your Vobiz trunk and rings your phone.` };
      }
      if (inbound) {
        const dur = t.result?.duration;
        return { kicker: "Test call passed", tone: "ok", title: `Your call reached ${agent}.`,
          body: `Vobiz logged the call${dur ? `: ${dur}s` : ""}, ended normally. Audio flowed both ways.` };
      }
      return { kicker: "Test call placed", tone: "ok", title: "Your phone should ring now.",
        body: `${agent} is calling out through ${partner} and your Vobiz trunk, from ${number}.` };
    }
    const dir = s?.direction || state.choices.direction;
    return { kicker: "Live", tone: "ok",
      title: dir === "outbound" ? `${agent} can now call out from ${number}.` : `Calls to ${number} now reach ${agent}.`,
      body: dir === "both" ? `${agent} can also call out through your Vobiz trunk. Both sides were cross-checked and match.`
        : "Both sides were cross-checked and match. Place a test call to hear it." };
  }
  const key = run.plan.find((k) => run.steps[k]?.status === "failed")
    || run.plan.find((k) => run.steps[k]?.status === "running");
  const step = key && run.steps[key];
  if (step?.status === "failed") {
    return { kicker: `Step ${key} stopped · ${sideName(step.side)}`, tone: "bad",
      title: step.error?.message || step.status_line,
      body: step.error?.hint || "Retry the step, or undo everything this run created." };
  }
  if (step) {
    return { kicker: `Step ${key} · ${sideName(step.side)}`, title: step.status_line, body: step.why };
  }
  const last = [...run.plan].reverse().find((k) => run.steps[k]?.status === "done");
  return last
    ? { kicker: `Step ${last} done`, title: run.steps[last].status_line, body: "" }
    : { kicker: "Starting", title: `Connecting Vobiz to ${partner}…`, body: "" };
}

function refreshRunMap() {
  const run = state.run;
  if (!run?.plan.length) return;
  const s = state.summary;
  LiveMap.mount(stage);
  LiveMap.update({ mode: runMode(), partner: run.partnerName || state.info?.name,
    number: s?.number || state.choices.number, agent: s?.agent_name || chosenAgentName(),
    direction: s?.direction || state.choices.direction, steps: runStepStatuses() });
  LiveMap.caption(runCaption());
  refreshRunStats();
}

setInterval(() => {
  if (state.run && !state.run.finishedAt && ["running", "undoing"].includes(state.run.state)) refreshRunStats();
}, 1000);

function setTopbarPartner(name) {
  const box = document.getElementById("topbar-partner");
  if (!box) return;
  box.hidden = !name;
  if (!name) return;
  box.hidden = false;
  box.replaceChildren(h("span", { class: "x" }, "×"), h("strong", {}, name));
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

// The Connect screen is a three-step wizard; the live map beside it follows every choice.
const WIZ_STEPS = ["Your keys", "Number and agent", "Review and connect"];

function keysOk() {
  const checks = state.validation?.checks || {};
  return Boolean(checks["0.1"]?.ok && checks["0.2"]?.ok);
}

function numberInUse() {
  return (state.validation?.warnings || []).find((w) => w.code === "number_in_use");
}

function pickBlockReason() {
  const c = state.choices;
  const preflight = state.validation?.checks?.["0.3"];
  if (!c.number) return "Pick a number to continue.";
  if (!c.agent_id) return "Pick an agent to continue.";
  if (preflight && !preflight.ok) return "Fix the check above to continue.";
  if (numberInUse() && !state.confirmMove) return "Confirm moving the number to continue.";
  return "";
}

function goToStep(step) {
  state.wizStep = step;
  renderConnect();
  document.querySelector("#app input, #app select")?.focus({ preventScroll: true });
}

async function verifyAndContinue() {
  const button = document.getElementById("wiz-next");
  if (button) {
    button.disabled = true;
    button.replaceChildren(h("span", { class: "spinner small-spin light", "aria-hidden": "true" }), "Verifying…");
  }
  if (!keysOk()) await validate();
  if (keysOk()) goToStep(2);
  else if (button) {
    button.disabled = false;
    button.replaceChildren("Verify keys", h("span", { "aria-hidden": "true" }, "→"));
  }
}

function paintChecks() {
  for (const key of ["0.1", "0.2"]) {
    const el = document.getElementById(`check-${key}`);
    const check = state.validation?.checks?.[key];
    if (!el || !check) continue;
    setCheck(el, check.ok, check.message, check.hint ? h("div", { class: "small" }, check.hint) : "",
      check.partner_message ? h("div", { class: "small mono" }, check.partner_message) : "");
  }
}

function renderConnect() {
  const info = state.info;
  document.body.classList.add("shell");
  setHero("One-click SIP connect", ["Connect Vobiz to ", h("span", { class: "accent" }, info.name)],
    "Set up both sides in one go, and watch every step happen.", 0, true);
  if (state.wizStep > 1 && !keysOk()) state.wizStep = 1;
  const step = state.wizStep;
  const body = step === 1 ? wizardKeys() : step === 2 ? wizardPick() : wizardReview();
  app.replaceChildren(h("div", { class: "card wizard" },
    h("div", { class: "wiz-top" },
      h("span", { class: "wiz-count" }, `Step ${step} of ${WIZ_STEPS.length}`),
      h("div", { class: "wiz-bar", "aria-hidden": "true" },
        WIZ_STEPS.map((_, i) => h("span", { class: i + 1 < step ? "done" : i + 1 === step ? "active" : "" })))),
    h("h2", { class: "wiz-title" }, WIZ_STEPS[step - 1]),
    h("div", { class: "wiz-body" }, body),
    h("div", { id: "action-error" }),
    wizardNav(step)));
  if (step === 1) paintChecks();
  app.scrollTop = 0;
  refreshBlueprint();
}

function wizardNav(step) {
  const back = h("button", { type: "button", onclick: () => goToStep(step - 1) }, "← Back");
  if (step === 1) {
    return h("div", { class: "wiz-nav" }, h("span", { class: "spacer" }),
      h("button", { id: "wiz-next", class: "primary", type: "button", onclick: verifyAndContinue },
        keysOk() ? "Next" : "Verify keys", h("span", { "aria-hidden": "true" }, "→")));
  }
  if (step === 2) {
    const reason = pickBlockReason();
    return h("div", { class: "wiz-nav" }, back, h("span", { class: "spacer" }),
      reason ? h("span", { class: "muted small" }, reason) : null,
      h("button", { class: "primary", type: "button", disabled: Boolean(reason), onclick: () => goToStep(3) },
        "Next", h("span", { "aria-hidden": "true" }, "→")));
  }
  return h("div", { class: "wiz-nav" }, back, h("span", { class: "spacer" }),
    h("button", { class: "primary big", type: "button", disabled: Boolean(pickBlockReason()), onclick: connect },
      "Connect", h("span", { "aria-hidden": "true" }, "→")));
}

function wizardKeys() {
  const info = state.info;
  const secretFields = info.key_fields.filter((f) => !f.choices.length);
  const field = (id, label, type, value, onInput, help) => [
    h("label", { for: id }, label, help ? h("a", { class: "help", href: help, target: "_blank",
      rel: "noopener" }, "Where is this?") : null),
    h("input", { id, type, value, autocomplete: "off", spellcheck: "false",
      oninput: (e) => { onInput(e.target.value.trim()); state.validation = null; }, onblur: scheduleValidate }),
  ];
  return h("form", { autocomplete: "off", onsubmit: (e) => { e.preventDefault(); verifyAndContinue(); } },
    h("p", { class: "wiz-sub" }, "Read-only checks first: nothing is created until you press Connect."),
    h("div", { class: "side-badge vobiz" }, "Vobiz"),
    field("vobiz-id", "Auth ID", "text", state.keys.vobiz_auth_id,
      (v) => { state.keys.vobiz_auth_id = v; }, state.vobizConsole),
    field("vobiz-token", "Auth Token", "password", state.keys.vobiz_auth_token,
      (v) => { state.keys.vobiz_auth_token = v; }, state.vobizConsole),
    h("div", { id: "check-0.1", class: "check pending" }),
    h("hr", { class: "divider" }),
    h("div", { class: "side-badge" }, info.name),
    secretFields.map((f) => field(`pk-${f.name}`, f.label, f.secret ? "password" : "text",
      state.keys.partner_keys[f.name] || "", (v) => { state.keys.partner_keys[f.name] = v; },
      f.help_url)),
    h("div", { id: "check-0.2", class: "check pending" }),
    h("button", { type: "submit", hidden: true }));
}

function wizardPick() {
  const v = state.validation;
  const c = state.choices;
  if (!c.agent_id && v.agents.length) c.agent_id = v.agents[0].id;
  const regionField = state.info.key_fields.find((f) => f.choices.length);
  const onChange = (key, revalidate) => (e) => {
    c[key] = e.target.value;
    if (key === "region") state.keys.partner_keys.region = c.region;
    if (revalidate) validate(); else renderConnect();
  };
  const warnings = v.warnings || [];
  const preflight = v.checks["0.3"];
  return [
    h("p", { class: "wiz-sub" }, "Which Vobiz number should reach which agent?"),
    h("label", { for: "number" }, "Number"),
    h("select", { id: "number", onchange: onChange("number", true) },
      h("option", { value: "" }, "Pick a number…"),
      v.numbers.map((n) => h("option", { value: n.number, selected: n.number === c.number },
        n.free ? n.number : `${n.number} — in use: ${n.route}`))),
    preflight && c.number ? (() => { const el = h("div"); setCheck(el, preflight.ok, preflight.message); return el; })() : null,
    warnings.map((w) => h("div", { class: "notice warn" }, w.message,
      w.hint ? h("div", { class: "small" }, w.hint) : null,
      w.code === "number_in_use" ? h("label", { class: "check-row" },
        h("input", { type: "checkbox", checked: state.confirmMove,
          onchange: (e) => { state.confirmMove = e.target.checked; renderConnect(); } }),
        `Yes, move ${c.number} off ${w.route}.`) : null,
      w.code === "earlier_run" ? h("label", { class: "check-row" },
        h("input", { type: "checkbox", checked: state.resumeConnection === w.connection_id,
          onchange: (e) => { state.resumeConnection = e.target.checked ? w.connection_id : null; } }),
        "Resume it and reuse its objects.") : null)),
    h("label", { for: "agent" }, "Agent"),
    h("select", { id: "agent", onchange: onChange("agent_id") },
      v.agents.map((a) => h("option", { value: a.id, selected: a.id === c.agent_id }, a.name))),
    h("div", { class: regionField ? "grid-2" : "" },
      h("div", {}, h("label", { for: "direction" }, "Calls"),
        h("select", { id: "direction", onchange: onChange("direction", true) },
          [["both", "Inbound and outbound"], ["inbound", "Inbound only"], ["outbound", "Outbound only"]]
            .map(([value, text]) => h("option", { value, selected: value === c.direction }, text)))),
      regionField ? h("div", {}, h("label", { for: "region" }, regionField.label),
        h("select", { id: "region", onchange: onChange("region") },
          regionField.choices.map((r) => h("option", { value: r, selected: r === (c.region || regionField.choices[0]) },
            r.toUpperCase())))) : null),
    h("label", { class: "toggle-row" },
      h("input", { type: "checkbox", checked: state.saveKeys,
        onchange: (e) => { state.saveKeys = e.target.checked; } }),
      h("span", {}, "Save my keys (encrypted) for Disconnect and later changes",
        h("span", { class: "muted small" }, "Off by default: keys are dropped after the run."))),
  ];
}

function wizardReview() {
  const c = state.choices;
  const regionField = state.info.key_fields.find((f) => f.choices.length);
  const rows = [
    ["Number", c.number],
    ["Agent", chosenAgentName()],
    ["Calls", { both: "Inbound and outbound", inbound: "Inbound only", outbound: "Outbound only" }[c.direction]],
    regionField ? [regionField.label, (c.region || regionField.choices[0]).toUpperCase()] : null,
    ["Keys", state.saveKeys ? "Saved, encrypted" : "Dropped after the run"],
  ].filter(Boolean);
  return [
    h("p", { class: "wiz-sub" }, "Everything Connect will create is listed here. Undo removes only these."),
    h("dl", { class: "review" }, rows.map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
    renderPreview(state.validation.plan_preview),
  ];
}

function renderPreview(preview) {
  const values = { partner: state.info.name, number: state.choices.number || "your number",
    agent: state.validation.agents.find((a) => a.id === state.choices.agent_id)?.name || "your agent" };
  const column = (side, title) => h("div", { class: side },
    h("span", { class: `side-badge ${side}` }, title),
    h("ul", {}, preview.filter((p) => p.side === side).map((p) => h("li", {}, fill(p.title, values)))));
  return h("div", { class: "preview" }, column("vobiz", "On Vobiz"), column("partner", `On ${state.info.name}`));
}

let validateTimer = null;
function scheduleValidate() {
  clearTimeout(validateTimer);
  validateTimer = setTimeout(validate, 150);
}

async function validate() {
  const k = state.keys;
  if (!(k.vobiz_auth_id && k.vobiz_auth_token) && !hasPartnerKeys()) return;
  state.checking = true;
  refreshBlueprint();
  for (const key of ["0.1", "0.2"]) {
    const el = document.getElementById(`check-${key}`);
    if (el && !state.validation?.checks?.[key]) {
      el.className = "check pending";
      el.replaceChildren(h("span", { class: "spinner small-spin", "aria-hidden": "true" }), "Checking…");
    }
  }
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
    state.checking = false;
    refreshBlueprint();
    showError(error);
    return;
  } finally {
    state.checking = false;
  }
  for (const key of ["0.1", "0.2"]) {
    const el = document.getElementById(`check-${key}`);
    const check = state.validation.checks[key];
    if (!el) continue;
    if (!check) { el.className = "check pending"; el.textContent = ""; continue; }
    setCheck(el, check.ok, check.message, check.hint ? h("div", { class: "small" }, check.hint) : "",
      check.partner_message ? h("div", { class: "small mono" }, check.partner_message) : "");
  }
  if (state.wizStep > 1) renderConnect(); else refreshBlueprint();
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
  run.startedAt ??= Date.now();
  if (event.type === "run") {
    run.state = event.state;
    if (["running", "undoing"].includes(event.state)) run.stoppedAt = null;
    if (event.state === "undoing") LiveMap.testCall(null, null);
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
    const before = run.testCall?.status;
    run.testCall = event;
    if (event.status !== before) LiveMap.testCall(state.testDirection || "outbound", event.status);
    if (run.state === "connected") {
      refreshRunMap();
      return renderTestCallStatus();
    }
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
      rows.push(h("div", { class: "phase" }, h("span", { class: "pn" }, String(phase)),
        fill(PHASES[phase] || "", { partner: run.partnerName })));
    }
    rows.push(renderStep(step, key === current && run.state !== "connected" && !undoing));
  }
  const finished = run.plan.filter((k) => ["done", "skipped"].includes(run.steps[k]?.status)).length;
  const undoItems = Object.values(run.undo);
  const undoDone = undoItems.filter((u) => u.status === "done").length;
  const percent = run.state === "undone" ? 100
    : undoing ? (undoItems.length ? Math.round((undoDone / undoItems.length) * 100) : 0)
    : Math.round((finished / run.plan.length) * 100);
  setTopbarPartner(run.partnerName);
  setHero(run.state === "undone" ? "Disconnected" : undoing ? "Undoing" : "Connecting",
    [run.state === "undone" ? "Disconnected from " : "Connecting Vobiz to ",
      h("span", { class: "accent" }, run.partnerName || "")],
    run.state === "undone"
      ? "Every object this run created was removed, on both sides. Nothing else was touched."
      : undoing ? "Removing what this run created…"
      : "Each step runs in order. If one fails, you can retry it or undo everything.",
    run.state === "undone" ? 0 : 1);
  document.body.classList.add("shell");
  refreshRunMap();
  const scroll = app.scrollTop;
  app.replaceChildren(
    undoing ? renderUndo() : "",
    h("div", { class: "card" },
      h("div", { class: "progress-head" },
        h("h2", { style: "margin:0" }, undoing ? "Removal" : "Setup steps"),
        h("span", { class: "count" }, undoing ? `${percent}%` : `Step ${index} of ${run.plan.length}`)),
      h("div", { class: `bar${undoing ? " undo" : ""}`, role: "progressbar", "aria-valuenow": String(percent),
        "aria-valuemin": "0", "aria-valuemax": "100" }, h("span", { style: `width:${percent}%` })),
      rows),
    h("div", { id: "action-error" }),
    h("div", { class: "actions dock" },
      run.state === "undone"
        ? h("button", { class: "primary", type: "button", onclick: startOver }, "Start again")
        : h("button", { class: "danger", type: "button", disabled: run.state === "undoing",
            onclick: () => undoRun("Cancel and undo") }, "Cancel and undo"),
      h("span", { class: "spacer" }),
      h("button", { type: "button", disabled: true }, "Test call (after 4.1)")),
  );
  app.scrollTop = scroll;
  app.querySelector(".step.current, .step.failed")?.scrollIntoView({ block: "nearest", behavior: "smooth" });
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
  const header = [h("span", { class: "num" }, step.step), isCurrent || failed ? step.status_line
    : status === "done" ? step.status_line || step.title : step.title];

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
    isCurrent && status === "running" ? h("span", { class: "side now" }, "Happening now") : link);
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
  state.summary = null;
  LiveMap.testCall(null, null);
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
  const card = (side, title) => h("div", { class: "card" },
    h("div", { class: `side-badge ${side}`, style: "margin-bottom:10px" }, title),
    h("ul", { class: "objects" }, summary.objects[side].map((o) => h("li", {},
      h("div", {}, h("div", { class: "type" }, o.type), h("div", { class: "muted small" }, o.label)),
      h("div", { class: "id" }, h("code", { title: o.id }, o.id), copyButton(o.id),
        o.console_link ? h("a", { href: o.console_link, target: "_blank", rel: "noopener" }, "Open ↗") : null)))));
  setTopbarPartner(summary.partner_name);
  state.run.finishedAt ??= Date.now();
  document.body.classList.add("shell");
  hero.replaceChildren(
    h("div", { class: "hero-text" },
      h("div", { class: "success-hero" },
        h("span", { class: "badge", "aria-hidden": "true" }, "✓"),
        h("div", {},
          h("span", { class: "live-pill" }, "Live"),
          h("h1", {}, summary.number, h("span", { class: "accent" }, " ↔ "), summary.agent_name || summary.agent_id),
          h("p", {}, `Vobiz and ${summary.partner_name} match on both sides.`)))),
    stepper(2));
  refreshRunMap();
  app.replaceChildren(
    h("div", { class: "card paths" }, h("h2", {}, "Call paths"), summary.call_paths.map((p) => h("p", {}, p))),
    h("div", { class: "objects-grid" },
      card("vobiz", "On Vobiz"),
      card("partner", `On ${summary.partner_name}`)),
    h("div", { id: "test-call-status" }),
    h("div", { id: "action-error" }),
    h("div", { class: "actions dock" },
      h("button", { class: "primary big", type: "button", onclick: openTestCall }, "Place a test call"),
      h("button", { type: "button", onclick: downloadSummary }, "Download JSON"),
      h("span", { class: "spacer" }),
      h("button", { class: "danger", type: "button", onclick: confirmDisconnect }, "Disconnect")),
  );
  app.scrollTop = 0;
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
        state.testDirection = chosen;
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
      h("button", { class: "danger solid", type: "button", onclick: async () => {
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

// --- Dashboard: pick a platform ----------------------------------------------------------

const PARTNER_ORDER = ["vapi", "elevenlabs", "retell"];
const PARTNER_BLURBS = {
  vapi: "Put a Vapi assistant on your Vobiz number, for calls in and out.",
  elevenlabs: "Put an ElevenLabs conversational agent on your Vobiz number.",
  retell: "Put a Retell AI agent on your Vobiz number, for calls in and out.",
};

function monogram(name) {
  const words = name.replace(/[^A-Za-z ]/g, " ").trim().split(/\s+/);
  return (words.length > 1 ? words[0][0] + words[1][0] : name.slice(0, 2)).toUpperCase();
}

function renderDashboard() {
  document.body.classList.remove("shell");
  state.source?.close();
  state.run = null;
  LiveMap.unmount();
  stage.replaceChildren();
  setTopbarPartner(null);
  document.title = "Vobiz Connect";
  setHero("Vobiz Connect", ["Connect your Vobiz numbers to ", h("span", { class: "accent" }, "voice AI")],
    "Pick a platform. Connect sets up both sides, Vobiz and the platform, and shows every step as it runs.",
    null);

  const partners = [...state.partners].sort((a, b) =>
    (PARTNER_ORDER.indexOf(a.key) + 99) % 99 - (PARTNER_ORDER.indexOf(b.key) + 99) % 99);
  const lines = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  lines.setAttribute("class", "hub-lines");
  lines.setAttribute("aria-hidden", "true");
  const hot = (key, on) => lines.querySelector(`[data-key="${key}"]`)?.classList.toggle("hot", on);
  const cards = partners.map((p) => {
    const regions = (p.regions || []).filter(Boolean).map((r) => (r === "global" ? "Global" : r.toUpperCase()));
    return h("button", { class: "pcard", type: "button", "data-key": p.key,
      onclick: () => choosePartner(p.key),
      onmouseenter: () => hot(p.key, true), onmouseleave: () => hot(p.key, false),
      onfocus: () => hot(p.key, true), onblur: () => hot(p.key, false) },
      h("span", { class: "pmono", "aria-hidden": "true" }, monogram(p.name)),
      h("span", { class: "pbody" },
        h("span", { class: "pname" }, p.name),
        h("span", { class: "pblurb" }, PARTNER_BLURBS[p.key] || `Put a ${p.name} agent on your Vobiz number.`),
        h("span", { class: "pmeta" },
          h("span", { class: "ptag" }, "Inbound + outbound"),
          regions.length ? h("span", { class: "ptag" }, `Regions: ${regions.join(", ")}`) : null)),
      h("span", { class: "pgo", "aria-hidden": "true" }, "Connect →"));
  });
  const hub = h("div", { class: "hub" }, lines,
    h("div", { class: "hub-source" },
      h("span", { class: "hub-icon", "aria-hidden": "true" }, "≋"),
      h("span", { class: "hub-name" }, "Vobiz"),
      h("span", { class: "hub-sub" }, "Your numbers"),
      h("span", { class: "hub-sub" }, "SIP trunking")),
    h("div", { class: "hub-targets" }, cards));
  app.replaceChildren(
    h("div", { class: "hub-head" }, h("h2", {}, "Choose a platform"),
      h("span", { class: "muted small" }, `${partners.length} supported`)),
    hub,
    h("div", { class: "how" },
      [["1", "Paste your keys", "Vobiz and the platform. We verify both before anything is created."],
       ["2", "Pick a number and an agent", "See exactly what will be built, on both sides."],
       ["3", "Watch it connect", "Every step runs live. Undo removes everything Connect created."]]
        .map(([n, t, d]) => h("div", { class: "how-step" }, h("span", { class: "how-n" }, n),
          h("div", {}, h("strong", {}, t), h("p", { class: "muted small" }, d))))));
  requestAnimationFrame(() => drawHubLines(hub, lines));
}

// Curves from the Vobiz hub to each platform card, with packets flowing along them.
function drawHubLines(hub, lines) {
  if (!hub.isConnected) return;
  const SVGNS = "http://www.w3.org/2000/svg";
  const box = hub.getBoundingClientRect();
  const src = hub.querySelector(".hub-source").getBoundingClientRect();
  lines.setAttribute("viewBox", `0 0 ${box.width} ${box.height}`);
  lines.replaceChildren();
  const x1 = src.right - box.left;
  const y1 = src.top + src.height / 2 - box.top;
  hub.querySelectorAll(".pcard").forEach((card, i) => {
    const r = card.getBoundingClientRect();
    const x2 = r.left - box.left;
    const y2 = r.top + r.height / 2 - box.top;
    const mid = (x1 + x2) / 2;
    const id = `hub-line-${card.dataset.key}`;
    const g = document.createElementNS(SVGNS, "g");
    g.setAttribute("class", "hub-line");
    g.dataset.key = card.dataset.key;
    const path = document.createElementNS(SVGNS, "path");
    path.setAttribute("id", id);
    path.setAttribute("d", `M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`);
    g.append(path);
    for (let k = 0; k < 2; k++) {
      const dot = document.createElementNS(SVGNS, "circle");
      dot.setAttribute("r", "3");
      const anim = document.createElementNS(SVGNS, "animateMotion");
      anim.setAttribute("dur", "2.8s");
      anim.setAttribute("begin", `${-(k * 1.4 + i * 0.5)}s`);
      anim.setAttribute("repeatCount", "indefinite");
      const mp = document.createElementNS(SVGNS, "mpath");
      mp.setAttribute("href", `#${id}`);
      mp.setAttributeNS("http://www.w3.org/1999/xlink", "xlink:href", `#${id}`);
      anim.append(mp);
      dot.append(anim);
      g.append(dot);
    }
    lines.append(g);
  });
}

window.addEventListener("resize", () => {
  const hub = document.querySelector(".hub");
  if (hub) drawHubLines(hub, hub.querySelector(".hub-lines"));
});

function resetForPartner(key) {
  state.source?.close();
  Object.assign(state, {
    partner: key,
    info: state.partners.find((p) => p.key === key) || null,
    validation: null,
    choices: { number: "", agent_id: "", direction: "both", region: "" },
    confirmMove: false,
    resumeConnection: null,
    run: null,
    summary: null,
    showApi: {},
    wizStep: 1,
  });
  // Vobiz keys carry over between platforms; the platform's own keys don't.
  state.keys.partner_keys = {};
  LiveMap.testCall(null, null);
}

function enterPartner(key) {
  resetForPartner(key);
  if (!state.info) {
    setHero("Vobiz Connect", `${key} isn't supported yet.`, "Pick one of the supported platforms.", null, true);
    app.replaceChildren();
    LiveMap.unmount();
    return;
  }
  setTopbarPartner(state.info.name);
  document.title = `Connect Vobiz to ${state.info.name}`;
  const runId = new URLSearchParams(location.hash.slice(1)).get("run");
  if (runId) openRun(runId); else renderConnect();
  window.scrollTo({ top: 0 });
}

function choosePartner(key) {
  history.pushState(null, "", `/?partner=${encodeURIComponent(key)}`);
  enterPartner(key);
}

function goHome() {
  history.pushState(null, "", "/");
  state.partner = null;
  renderDashboard();
  window.scrollTo({ top: 0 });
}

function route() {
  const key = new URLSearchParams(location.search).get("partner");
  if (key) enterPartner(key); else { state.partner = null; renderDashboard(); }
}

window.addEventListener("popstate", route);

async function start() {
  const data = await api("GET", "/partners");
  state.vobizConsole = data.vobiz_console;
  state.partners = data.partners;
  document.querySelector(".brand")?.addEventListener("click", (e) => { e.preventDefault(); goHome(); });
  route();
}

start().catch((error) => app.replaceChildren(h("div", { class: "notice bad" }, error.message)));
