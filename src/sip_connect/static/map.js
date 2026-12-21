"use strict";
// Live map: the call path from a phone to the agent, drawn as a diagram that builds itself as the
// run's steps finish. Inbound runs along the top lane (caller → agent), outbound along the bottom
// (agent → callee). It lives outside #app so its animations aren't restarted by re-renders.

const LiveMap = (() => {
  const SVG = "http://www.w3.org/2000/svg";
  const W = 1000;
  const H = 250;
  const LANE_Y = { in: 114, out: 160 };
  const NODES = {
    phone: { x: 0, w: 128, icon: "phone" },
    number: { x: 178, w: 140, icon: "hash" },
    vobiz: { x: 378, w: 190, icon: "trunk" },
    partner: { x: 628, w: 190, icon: "cloud" },
    agent: { x: 868, w: 132, icon: "agent" },
  };
  // Step → the object it builds, shown as a chip on its node.
  const CHIPS = {
    "1.1": ["vobiz", "SIP login"],
    "1.2": ["vobiz", "Outbound trunk"],
    "3.2": ["vobiz", "Inbound trunk"],
    "3.1": ["vobiz", "Forwarding address"],
    "2.1": ["partner", "Vobiz trunk"],
    "2.2": ["partner", "Vobiz IPs allowed"],
    "2.3": ["partner", "Number imported"],
    "2.5": ["partner", "Inbound address"],
    "3.3": ["number", "Linked to trunk"],
    "2.4": ["agent", "Attached"],
  };
  // A link carries calls once every step it needs is done. No needs: the phone network itself.
  const SEGMENTS = [
    { id: "in-1", lane: "in", from: "phone", to: "number", needs: [] },
    { id: "in-2", lane: "in", from: "number", to: "vobiz", needs: ["3.3"] },
    { id: "in-3", lane: "in", from: "vobiz", to: "partner", needs: ["2.2", "3.1", "3.2"] },
    { id: "in-4", lane: "in", from: "partner", to: "agent", needs: ["2.3", "2.4", "2.5"] },
    { id: "out-1", lane: "out", from: "agent", to: "partner", needs: ["2.4"] },
    { id: "out-2", lane: "out", from: "partner", to: "vobiz", needs: ["1.1", "1.2", "2.1"] },
    { id: "out-3", lane: "out", from: "vobiz", to: "number", needs: ["1.2"] },
    { id: "out-4", lane: "out", from: "number", to: "phone", needs: [] },
  ];
  const ICONS = {
    phone: '<path d="M6.6 3.5h2.6l1.3 3.6-1.9 1.3a11 11 0 0 0 5 5l1.3-1.9 3.6 1.3v2.6a2 2 0 0 1-2.2 2A15.6 15.6 0 0 1 4.6 5.7a2 2 0 0 1 2-2.2z"/>',
    hash: '<path d="M9 4 7.5 20M16.5 4 15 20M4.5 9h15.5M4 15h15.5"/>',
    trunk: '<rect x="4" y="4" width="16" height="6" rx="1.6"/><rect x="4" y="14" width="16" height="6" rx="1.6"/><path d="M8 7h.01M8 17h.01M12 7h4M12 17h4"/>',
    cloud: '<path d="M7.5 18.5h9.8a3.7 3.7 0 0 0 .6-7.4 5.6 5.6 0 0 0-10.9 1.2A3.1 3.1 0 0 0 7.5 18.5z"/>',
    agent: '<path d="M4 12h1.5M7.5 8v8M11 5v14M14.5 9v6M18 7v10M20.5 12H20"/>',
  };
  const MODE_LABEL = {
    blueprint: "Blueprint",
    building: "Building",
    checking: "Cross-checking",
    live: "Live",
    failed: "Needs attention",
    undoing: "Removing",
    removed: "Removed",
  };

  let root = null;
  let els = null;
  let lastCaptionKey = "";

  const svg = (tag, attrs = {}, ...children) => {
    const el = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    children.forEach((c) => el.append(c));
    return el;
  };
  const mpath = (lane) => {
    const el = svg("mpath", { href: `#lane-${lane}` });
    el.setAttributeNS("http://www.w3.org/1999/xlink", "xlink:href", `#lane-${lane}`);
    return el;
  };
  const div = (cls, text) => {
    const el = document.createElement("div");
    if (cls) el.className = cls;
    if (text !== undefined) el.textContent = text;
    return el;
  };
  const edges = (seg) => {
    const a = NODES[seg.from];
    const b = NODES[seg.to];
    return a.x < b.x ? [a.x + a.w, b.x] : [a.x, b.x + b.w];
  };

  function build() {
    root = div("livemap");
    root.setAttribute("role", "img");
    root.setAttribute("aria-label", "Diagram of the call path between a phone and your agent");

    const head = div("lm-head");
    const title = div("lm-title");
    const pill = div("lm-pill");
    title.append(div("lm-name", "Call path"), pill);
    const legend = div("lm-legend");
    legend.innerHTML = '<span class="lg in">Inbound <b>→</b> callers reach your agent</span>'
      + '<span class="lg out">Outbound <b>←</b> your agent calls out</span>';
    const stats = div("lm-stats");
    head.append(title, stats);

    const map = div("lm-map");
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", "aria-hidden": "true" });
    const defs = svg("defs");
    for (const [id, cls] of [["arw-dim", "arw dim"], ["arw-in", "arw in"], ["arw-out", "arw out"], ["arw-bad", "arw bad"]]) {
      defs.append(svg("marker", { id, viewBox: "0 0 10 10", refX: "8", refY: "5", markerWidth: "7",
        markerHeight: "7", orient: "auto-start-reverse", class: cls }, svg("path", { d: "M1 1.5 8 5 1 8.5" })));
    }
    s.append(defs);
    // Full-lane paths for packets: they slide behind the node cards, as if through them.
    const lanes = {
      in: svg("path", { id: "lane-in", d: `M ${NODES.phone.x + NODES.phone.w} ${LANE_Y.in} L ${NODES.agent.x} ${LANE_Y.in}`, class: "lane-track" }),
      out: svg("path", { id: "lane-out", d: `M ${NODES.agent.x} ${LANE_Y.out} L ${NODES.phone.x + NODES.phone.w} ${LANE_Y.out}`, class: "lane-track" }),
    };
    s.append(lanes.in, lanes.out);

    const segs = {};
    for (const seg of SEGMENTS) {
      const [x1, x2] = edges(seg);
      const y = LANE_Y[seg.lane];
      const d = `M ${x1} ${y} L ${x2 + (x2 > x1 ? -3 : 3)} ${y}`;
      const g = svg("g", { class: `seg ${seg.lane}` },
        svg("path", { d, class: "seg-base", "marker-end": "url(#arw-dim)" }),
        svg("path", { d, class: "seg-fill", pathLength: "1" }),
        svg("path", { d, class: "seg-flow", pathLength: "1" }));
      const mid = (x1 + x2) / 2;
      const tick = svg("g", { class: "seg-tick", transform: `translate(${mid} ${y})` },
        svg("circle", { r: "8" }), svg("path", { d: "M-3.4 0 -1 2.4 3.6 -2.4" }));
      g.append(tick);
      s.append(g);
      segs[seg.id] = g;
    }

    // Steady packets for the live state: three per lane, staggered.
    const packets = svg("g", { class: "packets" });
    for (const lane of ["in", "out"]) {
      for (let i = 0; i < 3; i++) {
        const dot = svg("circle", { r: "3.2", class: `pkt ${lane}` });
        dot.append(svg("animateMotion", { dur: "3.6s", begin: `${-i * 1.2}s`, repeatCount: "indefinite",
          rotate: "auto" }, mpath(lane)));
        packets.append(dot);
      }
    }
    s.append(packets);

    // A single bright pulse for a test call, started on demand.
    const pulse = {};
    for (const lane of ["in", "out"]) {
      const anim = svg("animateMotion", { dur: "2.4s", begin: "indefinite", fill: "freeze",
        calcMode: "spline", keyTimes: "0;1", keySplines: "0.45 0 0.25 1" }, mpath(lane));
      const g = svg("g", { class: `call-pulse ${lane}` },
        svg("circle", { r: "14", class: "halo" }), svg("circle", { r: "5", class: "core" }));
      g.append(anim);
      s.append(g);
      pulse[lane] = { g, anim };
    }
    map.append(s);

    const nodes = {};
    for (const [id, n] of Object.entries(NODES)) {
      const card = div(`lm-node n-${id}`);
      card.style.left = `${(n.x / W) * 100}%`;
      card.style.width = `${(n.w / W) * 100}%`;
      card.style.top = `${(((LANE_Y.in + LANE_Y.out) / 2) / H) * 100}%`;
      const icon = div("lm-icon");
      icon.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[n.icon]}</svg>`;
      const label = div("lm-label");
      const sub = div("lm-sub");
      const badge = div("lm-badge");
      const textBox = div("lm-text");
      textBox.append(label, sub);
      const headRow = div("lm-node-head");
      headRow.append(icon, textBox);
      const chips = div("lm-chips");
      card.append(headRow, badge, chips);
      if (id === "phone") card.append(div("rings"));
      if (id === "agent") {
        const wave = div("wave");
        for (let i = 0; i < 7; i++) wave.append(document.createElement("i"));
        card.append(wave);
      }
      map.append(card);
      nodes[id] = { card, label, sub, badge, chips, chipEls: {} };
    }
    for (const [step, [node, text]] of Object.entries(CHIPS)) {
      const chip = div("chip ghost");
      chip.dataset.step = step;
      const mark = document.createElement("span");
      mark.className = "chip-mark";
      chip.append(mark, document.createTextNode(text));
      nodes[node].chips.append(chip);
      nodes[node].chipEls[step] = chip;
    }
    map.append(div("scan"));

    const caption = div("lm-caption");
    const kicker = div("cap-kicker");
    const capTitle = div("cap-title");
    const capBody = div("cap-body");
    caption.append(kicker, capTitle, capBody);

    root.append(head, legend, map, caption);
    els = { pill, stats, map, segs, nodes, pulse, caption, kicker, capTitle, capBody };
  }

  // JS twin of steps.build_plan, for the blueprint before a run exists.
  function blueprintPlan(direction) {
    const all = ["1.1", "1.2", "2.1", "2.2", "2.3", "2.4", "2.5", "3.1", "3.2", "3.3", "4.1"];
    if (direction === "outbound") return all.filter((k) => k !== "2.2" && k[0] !== "3");
    if (direction === "inbound") return all.filter((k) => k !== "2.1" && k[0] !== "1");
    return all;
  }

  /**
   * model: { mode, partner, number, agent, direction, steps: {key: status}, verified: {vobiz, partner} }
   * Step status: pending | running | done | skipped | failed | removing | removed. Keys not in
   * steps aren't part of this plan.
   */
  function update(model) {
    if (!root) build();
    const { mode, direction = "both" } = model;
    const steps = model.steps || Object.fromEntries(blueprintPlan(direction).map((k) => [k, "pending"]));
    root.dataset.mode = mode;
    els.pill.textContent = MODE_LABEL[mode] || mode;
    els.pill.className = `lm-pill ${mode}`;
    els.map.classList.toggle("checking", mode === "checking");

    const n = els.nodes;
    n.phone.label.textContent = "Phones";
    n.phone.sub.textContent = "PSTN";
    n.number.label.textContent = "Your number";
    const blueprint = mode === "blueprint";
    n.number.sub.textContent = model.number || (blueprint ? "Pick a number" : "Your number");
    n.vobiz.label.textContent = "Vobiz";
    n.vobiz.sub.textContent = "SIP trunking";
    n.partner.label.textContent = model.partner || "Partner";
    n.partner.sub.textContent = "Voice AI";
    n.agent.label.textContent = model.agent || "Your agent";
    n.agent.sub.textContent = "AI agent";
    for (const [id, node] of Object.entries(n)) {
      node.card.classList.toggle("unset", blueprint && ((id === "number" && !model.number) || (id === "agent" && !model.agent)));
    }

    const verified = model.verified || {};
    for (const side of ["vobiz", "partner"]) {
      const v = verified[side];
      const badge = n[side].badge;
      badge.className = `lm-badge ${v === true ? "ok" : v === false ? "bad" : v === "checking" ? "checking" : ""}`;
      badge.textContent = v === true ? "Key verified" : v === false ? "Key rejected" : v === "checking" ? "Checking key…" : "";
    }

    const active = new Set();
    for (const [step, [node]] of Object.entries(CHIPS)) {
      const chip = n[node].chipEls[step];
      const status = steps[step];
      chip.hidden = status === undefined;
      const cls = { done: "done", skipped: "done", running: "run", failed: "failed", removing: "removing" }[status] || "ghost";
      if (!chip.classList.contains(cls)) chip.className = `chip ${cls}`;
      if (status === "running" || status === "removing" || status === "failed") active.add(node);
    }
    for (const [id, node] of Object.entries(n)) {
      node.card.classList.toggle("active", active.has(id));
      node.card.classList.toggle("bad", Object.entries(CHIPS).some(([k, [nd]]) => nd === id && steps[k] === "failed"));
    }

    const lanes = { in: direction !== "outbound", out: direction !== "inbound" };
    for (const seg of SEGMENTS) {
      const g = els.segs[seg.id];
      const needs = seg.needs.filter((k) => k in steps);
      const st = needs.map((k) => steps[k]);
      let state;
      if (!lanes[seg.lane]) state = "off";
      else if (!seg.needs.length) state = mode === "live" ? "built" : "existing";
      else if (st.includes("failed")) state = "failed";
      else if (st.includes("running") || st.includes("removing")) state = "building";
      else if (st.length && st.every((s) => s === "done" || s === "skipped")) state = "built";
      else state = "planned";
      g.setAttribute("class", `seg ${seg.lane} ${state}`);
      g.querySelector(".seg-base").setAttribute("marker-end", `url(#${
        state === "failed" ? "arw-bad" : state === "built" ? `arw-${seg.lane}` : "arw-dim"})`);
    }
    root.classList.toggle("lane-in-off", !lanes.in);
    root.classList.toggle("lane-out-off", !lanes.out);
  }

  /** Narration under the map: kicker (small caps), title, body. Fades when the text changes. */
  function caption({ kicker = "", title = "", body = "", tone = "" }) {
    if (!root) build();
    const key = `${kicker}|${title}|${body}|${tone}`;
    if (key === lastCaptionKey) return;
    lastCaptionKey = key;
    els.kicker.textContent = kicker;
    els.capTitle.textContent = title;
    els.capBody.textContent = body;
    els.caption.className = `lm-caption ${tone}`;
    void els.caption.offsetWidth; // restart the fade
    els.caption.classList.add("fresh");
  }

  /** Stats in the head row: [[label, value], ...]. */
  function stats(pairs) {
    if (!root) build();
    els.stats.replaceChildren(...pairs.map(([label, value]) => {
      const item = div("stat");
      item.append(div("stat-v", value), div("stat-l", label));
      return item;
    }));
  }

  /** Test call visuals. kind: outbound | inbound; status: running | done | failed | null (clear). */
  let callTimer = null;
  function testCall(kind, status) {
    if (!root) build();
    const phone = els.nodes.phone.card;
    const agent = els.nodes.agent.card;
    clearTimeout(callTimer);
    phone.classList.remove("ringing", "waiting");
    agent.classList.remove("talking");
    root.classList.toggle("call-failed", status === "failed");
    if (!status || status === "failed") return;
    if (kind === "inbound" && status === "running") {
      phone.classList.add("waiting");
      return;
    }
    if (status !== "done") return;
    // The call leaves along its lane, then the far end reacts.
    const [lane, target, cls] = kind === "outbound" ? ["out", phone, "ringing"] : ["in", agent, "talking"];
    fire(lane);
    callTimer = setTimeout(() => {
      target.classList.add(cls);
      callTimer = setTimeout(() => target.classList.remove(cls), 9000);
    }, 2300);
  }

  function fire(lane) {
    const { g, anim } = els.pulse[lane];
    g.classList.remove("go");
    void g.getBoundingClientRect();
    g.classList.add("go");
    anim.beginElement();
  }

  function mount(container) {
    if (!root) build();
    if (root.parentNode !== container) container.replaceChildren(root);
  }

  function unmount() {
    root?.remove();
  }

  return { mount, unmount, update, caption, stats, testCall, CHIPS };
})();
