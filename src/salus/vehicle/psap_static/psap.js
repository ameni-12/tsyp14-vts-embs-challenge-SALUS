// SALUS emergency centre console. Plain DOM, no libraries, no network beyond this origin.
// Every value from a report is set with textContent: nothing a car sends becomes markup.
"use strict";

const STATUS_LABEL = {
  new: "New", acknowledged: "Acknowledged", dispatched: "Unit dispatched", resolved: "Resolved",
};
const NEXT_STEPS = {
  new: [["acknowledged", "Acknowledge"], ["resolved", "Close (no unit)"]],
  acknowledged: [["dispatched", "Dispatch unit"], ["resolved", "Close (no unit)"]],
  dispatched: [["resolved", "Resolve"]],
  resolved: [],
};
const CLASS_CSS = { C1_CARDIAC: "c1", C2_SEIZURE: "c2", C3_UNCERTAIN: "c3" };
const CLASS_LABEL = { C1_CARDIAC: "Cardiac", C2_SEIZURE: "Seizure", C3_UNCERTAIN: "Uncertain" };
const SVG = "http://www.w3.org/2000/svg";

const state = {
  snap: null, selected: null, offset: 0, known: null, chime: false, audio: null,
  pollTimer: null, message: "",
};

const $ = (id) => document.getElementById(id);

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") node.className = v; else node.setAttribute(k, v);
  }
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function svg(tag, attrs) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
  return node;
}

// ---- time -----------------------------------------------------------------------------
function serverNow() { return Date.now() / 1000 + state.offset; }

function ago(unix) {
  const s = Math.max(0, Math.floor(serverNow() - unix));
  const m = Math.floor(s / 60);
  const h = Math.floor(m / 60);
  if (h) return `${h}h ${String(m % 60).padStart(2, "0")}m`;
  return `${m}:${String(s % 60).padStart(2, "0")}`;
}

function clock(unix) {
  return new Date(unix * 1000).toLocaleTimeString([], { hour12: false });
}

function tick() {
  for (const node of document.querySelectorAll("[data-since]")) {
    node.textContent = ago(Number(node.dataset.since));
  }
}

// ---- operator identity ------------------------------------------------------------------
function operatorName() {
  const input = $("operator");
  const name = input.value.trim();
  input.classList.toggle("missing", !name);
  return name;
}

function setupOperator() {
  const input = $("operator");
  input.value = localStorage.getItem("salus.operator") || "";
  input.addEventListener("input", () => {
    localStorage.setItem("salus.operator", input.value.trim());
    input.classList.remove("missing");
  });
  $("who").addEventListener("submit", (e) => e.preventDefault());
}

// ---- chime (Web Audio, only after a user click: browser autoplay rules) -------------------
function setupChime() {
  const button = $("chime");
  button.addEventListener("click", () => {
    state.chime = !state.chime;
    if (state.chime && !state.audio) state.audio = new AudioContext();
    button.setAttribute("aria-pressed", String(state.chime));
    button.textContent = state.chime ? "Chime on" : "Chime off";
    if (state.chime) chime();
  });
}

function chime() {
  if (!state.chime || !state.audio) return;
  const ctx = state.audio;
  [880, 660, 880].forEach((freq, i) => {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    const t = ctx.currentTime + i * 0.22;
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, t);
    gain.gain.exponentialRampToValueAtTime(0.3, t + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.2);
    osc.connect(gain).connect(ctx.destination);
    osc.start(t);
    osc.stop(t + 0.21);
  });
}

// ---- live connection ----------------------------------------------------------------------
function setLive(on, text) {
  const live = $("live");
  live.classList.toggle("on", on);
  live.classList.toggle("off", !on);
  $("live-text").textContent = text;
}

function connect() {
  if (!("EventSource" in window)) { startPolling(); return; }
  const source = new EventSource("/api/stream");
  source.addEventListener("board", (e) => {
    stopPolling();
    setLive(true, "LIVE");
    apply(JSON.parse(e.data));
  });
  source.addEventListener("error", () => {
    setLive(false, "reconnecting");
    startPolling();  // keep the board fresh while the stream is down
  });
}

function startPolling() {
  if (state.pollTimer) return;
  state.pollTimer = setInterval(refresh, 3000);
}

function stopPolling() {
  clearInterval(state.pollTimer);
  state.pollTimer = null;
}

async function refresh() {
  try {
    const response = await fetch("/api/incidents", { cache: "no-store" });
    if (response.ok) apply(await response.json());
  } catch (_) { /* the stream or the next poll will catch up */ }
}

function apply(snap) {
  state.snap = snap;
  state.offset = snap.server_unix - Date.now() / 1000;
  const ids = new Set(snap.incidents.map((i) => i.id));
  if (state.known) {
    const fresh = snap.incidents.filter((i) => !state.known.has(i.id));
    if (fresh.length) {
      chime();
      if (state.selected === null) state.selected = fresh[0].id;
    }
  }
  state.known = ids;
  if (state.selected !== null && !ids.has(state.selected)) state.selected = null;
  render();
}

// ---- rendering ------------------------------------------------------------------------------
function render() {
  const snap = state.snap;
  const k = snap.kpis;
  $("k-open").textContent = k.open;
  $("k-unack").textContent = k.unacknowledged;
  $("k-mtta").textContent = k.mean_ack_s === null ? "-" : formatSeconds(k.mean_ack_s);
  $("k-rej").textContent = k.rejected;
  $("k-class").replaceChildren(...Object.entries(k.by_class).map(([cls, n]) =>
    el("span", { class: `pill ${CLASS_CSS[cls]}` }, `${CLASS_LABEL[cls]} `, el("b", {}, n))));
  $("watchers").textContent = snap.watchers ? `· ${snap.watchers} console(s)` : "";
  renderFeed(snap.incidents);
  renderDetail(snap.incidents.find((i) => i.id === state.selected));
  tick();
}

function formatSeconds(s) {
  return s < 90 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

function renderFeed(incidents) {
  const feed = $("feed");
  if (!incidents.length) {
    feed.replaceChildren(el("li", { class: "empty" }, "No reports yet. Waiting for vehicles."));
    return;
  }
  feed.replaceChildren(...incidents.map((i) => {
    const css = CLASS_CSS[i.class] || "c3";
    const card = el("li", {
      class: `card ${css} st-${i.status}${i.id === state.selected ? " selected" : ""}`,
      tabindex: "0", role: "button", "aria-label": `Incident ${i.id}, ${i.class}, ${i.status}`,
    },
      el("div", { class: "card-top" },
        el("span", { class: "cls" }, i.class),
        el("span", { class: "ago", "data-since": i.received_unix }, ""),
        el("span", { class: `status ${i.status}` }, STATUS_LABEL[i.status])),
      el("div", { class: "card-mid" },
        el("span", {}, `#${i.id} · event ${i.event_id}`),
        el("span", {}, `${i.confidence_pct} % confidence`),
        el("span", {}, `received ${clock(i.received_unix)}`)),
      el("div", { class: "card-sub" },
        `${i.families.join(", ") || "-"} · ${i.lat_deg.toFixed(5)}, ${i.lon_deg.toFixed(5)}`
        + ` · ${i.speed_kmh} km/h · ${i.occupants} occupant(s)`),
      el("div", { class: "card-vitals" }, i.vitals_line.replace("; SIMULATED (demo)", ""), " ",
        i.simulated ? el("span", { class: "sim" }, "SIMULATED (demo)") : null));
    const pick = () => { state.selected = i.id; state.message = ""; render(); };
    card.addEventListener("click", pick);
    card.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); }
    });
    return card;
  }));
}

function renderDetail(i) {
  const detail = $("detail");
  if (!i) {
    detail.replaceChildren(el("p", { class: "hint" },
      "Select an incident to see guidance, readings and the map."));
    return;
  }
  const css = CLASS_CSS[i.class] || "c3";
  const v = i.vitals;
  const actions = el("div", { class: "d-actions" },
    el("span", { class: `status ${i.status}` }, STATUS_LABEL[i.status]),
    ...NEXT_STEPS[i.status].map(([to, label]) => {
      const button = el("button", { type: "button" }, label);
      button.addEventListener("click", () => act(i.id, to, button));
      return button;
    }),
    el("span", { class: "msg", role: "status" }, state.message));

  const facts = el("dl", { class: "facts" });
  const fact = (name, value, alarm) => {
    if (value === null || value === undefined) return;
    facts.append(el("dt", {}, name), el("dd", alarm ? { class: "alarm" } : {}, value));
  };
  fact("Pulse", v.pulse, v.pulse === "no pulse measured");
  fact("Pulse rhythm", v.irregular);
  fact("ECG", v.ecg, v.ecg && v.ecg.startsWith("ECG no beats"));
  fact("ECG rhythm", v.ecg_rhythm, i.vitals.ecg_rhythm && !v.ecg_rhythm.includes("normal"));
  fact("Breathing", v.breathing || "not measured", v.breathing === "no breathing");
  fact("Families fired", i.families.join(", ") || "-");
  fact("Confidence", `${i.confidence_pct} %`);
  fact("Speed at report", `${i.speed_kmh} km/h`);
  fact("Occupants", i.occupants);
  fact("Event time", `${clock(i.event_unix)} (vehicle clock)`);

  const log = el("ul", { class: "log" },
    el("li", {}, `${clock(i.received_unix)} · report received and opened`),
    ...i.log.map((a) => el("li", {}, `${clock(a.unix)} · ${STATUS_LABEL[a.status]} by ${a.operator}`)));

  detail.replaceChildren(
    el("div", { class: "d-head" },
      el("div", {}, el("h3", {}, i.guidance.label),
        el("span", { class: "code" }, `${i.class} · incident #${i.id} · event ${i.event_id}`)),
      el("div", { class: "d-ago" }, el("span", { class: "ago", "data-since": i.received_unix }, ""),
        el("span", { class: "note" }, "since received"))),
    i.simulated ? el("div", { class: "banner" },
      "SIMULATED (demo): these readings come from the demo, not a real patient.") : null,
    actions,
    el("div", { class: "d-cols" },
      el("div", {},
        el("div", { class: "box" }, el("h4", {}, "What it means"),
          el("p", { class: "meaning" }, i.guidance.meaning)),
        el("div", { class: `box aid ${css}` }, el("h4", {}, "Read to the bystander"),
          el("ol", {}, ...i.guidance.first_aid.map((step) => el("li", {}, step)))),
        el("div", { class: "box" }, el("h4", {}, "Readings at the stop"), facts,
          el("p", { class: "note" }, "Sensor readings, not a diagnosis."))),
      el("div", {},
        el("div", { class: "box map" }, el("h4", {}, "Position"), drawMap(i)),
        el("div", { class: "box" }, el("h4", {}, "Action log"), log))));
}

// ---- dispatcher actions -----------------------------------------------------------------------
async function act(id, status, button) {
  const operator = operatorName();
  if (!operator) {
    state.message = "Type your operator name first (top right).";
    render();
    $("operator").focus();
    return;
  }
  button.disabled = true;
  try {
    const response = await fetch(`/api/incidents/${id}/status`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ status, operator }),
    });
    const body = await response.json().catch(() => ({}));
    state.message = response.ok ? "" : (body.error || `refused (${response.status})`);
  } catch (_) {
    state.message = "Network error, try again.";
  }
  await refresh();
}

// ---- map: stylised Tunisia, 1 degree grid, no tiles -------------------------------------------
const MAP = { west: 7.2, east: 12.0, south: 30.0, north: 37.6, w: 300, h: 0 };
MAP.h = Math.round(MAP.w * (MAP.north - MAP.south) /
  ((MAP.east - MAP.west) * Math.cos((33.8 * Math.PI) / 180)));
const TUNISIA = [  // [lon, lat], rough outline, clockwise from Tabarka
  [8.75, 36.95], [9.2, 37.23], [9.87, 37.33], [10.2, 37.18], [10.3, 36.9], [10.6, 36.87],
  [11.05, 37.07], [11.12, 36.85], [10.6, 36.4], [10.65, 35.83], [10.83, 35.77], [11.07, 35.5],
  [11.15, 35.23], [10.75, 34.73], [10.1, 33.88], [10.75, 33.7], [11.1, 33.5], [11.57, 33.17],
  [11.5, 32.4], [10.7, 32.0], [10.25, 31.4], [9.5, 30.23], [9.05, 32.1], [8.3, 32.5],
  [7.6, 33.3], [7.5, 34.1], [8.25, 34.65], [8.3, 35.3], [8.4, 35.8], [8.3, 36.45], [8.6, 36.9],
];

function project(lon, lat) {
  return [(lon - MAP.west) / (MAP.east - MAP.west) * MAP.w,
    (MAP.north - lat) / (MAP.north - MAP.south) * MAP.h];
}

function drawMap(incident) {
  const root = svg("svg", { viewBox: `0 0 ${MAP.w} ${MAP.h}`, role: "img",
    "aria-label": `Map, incident at ${incident.lat_deg.toFixed(5)}, ${incident.lon_deg.toFixed(5)}` });
  for (let lon = Math.ceil(MAP.west); lon <= MAP.east; lon += 1) {
    const [x] = project(lon, MAP.south);
    root.append(svg("line", { x1: x, y1: 0, x2: x, y2: MAP.h, stroke: "#c3d3de", "stroke-width": 1 }));
    const label = svg("text", { x: x + 2, y: MAP.h - 4, "font-size": 10, fill: "#55636e" });
    label.textContent = `${lon}°E`;
    root.append(label);
  }
  for (let lat = Math.ceil(MAP.south); lat <= MAP.north; lat += 1) {
    const [, y] = project(MAP.west, lat);
    root.append(svg("line", { x1: 0, y1: y, x2: MAP.w, y2: y, stroke: "#c3d3de", "stroke-width": 1 }));
    const label = svg("text", { x: 3, y: y - 3, "font-size": 10, fill: "#55636e" });
    label.textContent = `${lat}°N`;
    root.append(label);
  }
  root.append(svg("polygon", {
    points: TUNISIA.map(([lon, lat]) => project(lon, lat).join(",")).join(" "),
    fill: "#fbfaf6", stroke: "#111315", "stroke-width": 2, "stroke-linejoin": "round",
  }));
  for (const other of state.snap.incidents) {
    if (other.id === incident.id || other.status === "resolved") continue;
    const [x, y] = project(other.lon_deg, other.lat_deg);
    if (inside(other)) {
      root.append(svg("circle", { cx: x, cy: y, r: 5, fill: "#8a8f95", stroke: "#fff", "stroke-width": 1.5 }));
    }
  }
  const wrap = el("div", {}, root);
  const coords = `${incident.lat_deg.toFixed(5)}° N, ${incident.lon_deg.toFixed(5)}° E`;
  if (inside(incident)) {
    const [x, y] = project(incident.lon_deg, incident.lat_deg);
    const color = { c1: "#c8102e", c2: "#b35900", c3: "#3346a8" }[CLASS_CSS[incident.class] || "c3"];
    root.append(svg("circle", { cx: x, cy: y, r: 16, fill: color, opacity: 0.25 }));
    root.append(svg("circle", { cx: x, cy: y, r: 7, fill: color, stroke: "#fff", "stroke-width": 2.5 }));
    wrap.append(el("div", { class: "coords" }, coords));
  } else {
    const none = incident.lat_deg === 0 && incident.lon_deg === 0;
    wrap.append(el("div", { class: "coords" }, coords),
      el("p", { class: "note" }, none ? "No GPS fix in this report (0, 0): ask the caller for "
        + "the road and the nearest kilometre marker." : "Outside the map area."));
  }
  return wrap;
}

function inside(i) {
  return i.lon_deg >= MAP.west && i.lon_deg <= MAP.east &&
    i.lat_deg >= MAP.south && i.lat_deg <= MAP.north && !(i.lat_deg === 0 && i.lon_deg === 0);
}

// ---- start ------------------------------------------------------------------------------------
document.addEventListener("DOMContentLoaded", () => {
  setupOperator();
  setupChime();
  refresh();
  connect();
  setInterval(tick, 1000);
});
