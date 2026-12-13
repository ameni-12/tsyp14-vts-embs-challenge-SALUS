"use strict";
// SALUS demo console. Live state over Server-Sent Events; buttons POST JSON to this origin.
// Every value is written with textContent: nothing received is ever parsed as HTML.

const STEPS = ["MONITORING", "SUSPECT", "ALERT", "VERIFICATION", "MRM_REQUESTED",
               "DECELERATING", "STOPPED"];
const $ = (id) => document.getElementById(id);

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function fmt(n, digits = 0) {
  return typeof n === "number" && isFinite(n) ? n.toFixed(digits) : "–";
}

function toast(text, error = false) {
  const box = $("toast");
  box.textContent = text;
  box.classList.toggle("error", error);
}

async function post(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
    credentials: "same-origin",
    cache: "no-store",
  });
  let data = {};
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

async function press(button, path, body, done) {
  button.disabled = true;
  try {
    const data = await post(path, body);
    toast(done(data));
  } catch (err) {
    toast(err.message, true);
  } finally {
    button.disabled = false;
  }
}

// ---------------------------------------------------------------- rendering

function renderState(s) {
  const pill = $("state-pill");
  pill.dataset.state = s.state || "NONE";
  $("state-name").textContent = s.state || "starting…";
  $("clock").textContent = `t = ${fmt(s.t, 0)} s`;

  // The current episode: everything since the latest return to MONITORING.
  let from = 0;
  s.timeline.forEach((entry, i) => { if (entry.state === "MONITORING") from = i; });
  const seen = new Map();
  for (const entry of s.timeline.slice(from)) seen.set(entry.state, entry.t);
  const steps = $("steps");
  steps.replaceChildren();
  for (const name of STEPS) {
    const li = el("li", seen.has(name) ? "done" : "");
    li.append(el("span", "", name.replace("_", " ")),
              el("span", "when", seen.has(name) ? `${fmt(seen.get(name), 1)} s` : ""));
    if (name === s.state) {
      li.classList.add("done", "current");
      li.dataset.state = name;
    }
    steps.append(li);
  }
  const log = $("log");
  log.replaceChildren();
  for (const entry of s.timeline.slice().reverse()) {
    const detail = entry.detail ? ` · ${entry.detail}` : "";
    log.append(el("li", "", `${fmt(entry.t, 1)} s  ${entry.state}${detail}`));
  }
}

function renderDemo(d) {
  if (!d) return;
  $("story-tag").textContent = `story: ${d.story}`;
  let line = "No event: ordinary driving.";
  if (d.event_at_s !== null) {
    line = d.since_event_s < 0
      ? `${d.story} event starts in ${fmt(-d.since_event_s, 1)} s`
      : `${d.story} event started ${fmt(d.since_event_s, 0)} s ago`;
  }
  $("event-line").textContent = line;
}

function tile(name, value, sub, alarm) {
  const t = el("div", alarm ? "tile alarm" : "tile");
  t.append(el("div", "name", name), el("div", "value", value), el("div", "sub", sub));
  return t;
}

function renderReadings(r, line) {
  const tiles = $("tiles");
  tiles.replaceChildren();
  const p = r.pulse, e = r.ecg, b = r.breathing, m = r.motion, y = r.eyes;
  tiles.append(
    tile("Pulse (grip)", p ? (p.hr_bpm ? fmt(p.hr_bpm) : "none") : "–",
         p ? `bpm · ${p.quality || "?"}` : "no reading", p && !p.hr_bpm),
    tile("ECG (belt)", e ? (e.hr_bpm ? fmt(e.hr_bpm) : "flat") : "–",
         e ? `${(e.rhythm || "").replaceAll("_", " ").toLowerCase()}` +
             (e.ventricular_pct ? ` · V ${fmt(e.ventricular_pct)} %` : "") : "no reading",
         e && (e.rhythm === "NO_BEATS" || e.rhythm === "FREQUENT_VENTRICULAR")),
    tile("Breathing", b ? fmt(b.rate_bpm) : "–", b ? "per min (belt)" : "no reading",
         b && b.rate_bpm === 0),
    tile("Wheel", m ? m.state : "–", "motion sensor", m && m.state !== "normal"),
    tile("Eyes / head", y ? y.state : "–", y ? `head ${y.head || "?"} · ${y.source}` : "no reading",
         y && (y.state === "closed" || y.head === "down")),
  );
  $("readings-line").textContent = line;
}

function renderFusion(families, decision) {
  const bars = $("bars");
  bars.replaceChildren();
  for (const [name, f] of Object.entries(families)) {
    const bar = el("div", f.fired ? "bar fired" : "bar");
    const label = el("div", "label");
    label.append(el("span", "", name.toLowerCase()),
                 el("span", "", `${fmt(f.score * 100)} %${f.quality > 0 ? "" : " · no signal"}`));
    const track = el("div", "track");
    const fill = el("div", "fill");
    fill.style.width = `${Math.round(Math.max(0, Math.min(1, f.score)) * 100)}%`;
    track.append(fill);
    bar.append(label, track);
    bars.append(bar);
  }
  $("decision").textContent = decision
    ? `score ${fmt(decision.score * 100)} % · ${decision.triggered ? "TRIGGERED" : "quiet"} · ${decision.event_class}`
    : "";
}

function renderCar(car) {
  const flags = $("car-flags");
  flags.replaceChildren();
  if (!car) {
    $("speed").textContent = "–";
    flags.append(el("span", "chip warn", "car offline: start python -m salus.vehicle"));
    return;
  }
  $("speed").textContent = fmt(car.speed_kmh, 0);
  flags.append(el("span", "chip", `throttle ${car.accel_pct} %`));
  if (car.brake_pct) flags.append(el("span", "chip", `brake ${car.brake_pct} %`));
  if (car.hazards_on) flags.append(el("span", "chip alarm", "hazards on"));
  if (car.doors_unlocked) flags.append(el("span", "chip ok", "doors unlocked"));
}

let cameraStarted = false;
function renderCamera(cam) {
  const img = $("camera"), ph = $("camera-placeholder");
  if (cam.enabled && !cameraStarted) {
    cameraStarted = true;
    img.src = "/api/camera.mjpg";
    $("camera-why").textContent = "Waiting for the first frame…";
    $("camera-note").textContent = "live, analysed on the laptop";
  }
  const live = cam.enabled && cam.summary;
  img.hidden = !live;
  ph.hidden = Boolean(live);
  const chips = $("camera-chips");
  chips.replaceChildren();
  if (!cam.enabled) {
    chips.append(el("span", "chip", "driver camera simulated"));
    return;
  }
  if (!cam.summary) return;
  const s = cam.summary;
  chips.append(
    el("span", s.face ? "chip ok" : "chip warn", s.face ? "face found" : "no face"),
  );
  if (s.face) {
    chips.append(
      el("span", s.eyes === "closed" ? "chip alarm" : "chip ok", `eyes ${s.eyes}`),
      el("span", s.head_drop ? "chip alarm" : "chip ok", s.head_drop ? "head drop" : "head up"),
    );
  }
  chips.append(
    el("span", s.score >= 0.5 ? "chip alarm" : "chip", `camera score ${fmt(s.score * 100)} %`),
  );
}

function renderPhone(phone) {
  const paired = $("paired");
  if (!phone.enabled) {
    paired.textContent = "phone page off (--no-phone)";
    paired.className = "paired";
    $("qr-btn").hidden = true;
    return;
  }
  paired.textContent = phone.paired ? "Paired ✓" : "Not paired";
  paired.className = phone.paired ? "paired yes" : "paired no";
}

function render(s) {
  renderState(s);
  renderDemo(s.demo);
  renderReadings(s.readings || {}, s.readings_line || "");
  renderFusion(s.families || {}, s.decision);
  renderCar(s.car);
  renderCamera(s.webcam);
  renderPhone(s.phone);
}

// ---------------------------------------------------------------- wiring

function connect() {
  const source = new EventSource("/api/events");
  source.onmessage = (msg) => {
    try { render(JSON.parse(msg.data)); } catch (err) { console.error(err); }
  };
  source.onerror = () => {
    $("state-name").textContent = "console offline";
    $("state-pill").dataset.state = "NONE";
  };
}

document.addEventListener("DOMContentLoaded", () => {
  for (const button of document.querySelectorAll("button[data-story]")) {
    button.addEventListener("click", () => press(button, "/api/story",
      { story: button.dataset.story },
      (d) => d.story === "normal" ? "Back to normal driving." : `${d.story}: event started.`));
  }
  for (const button of document.querySelectorAll("button[data-kmh]")) {
    button.addEventListener("click", () => press(button, "/api/car/drive",
      { kmh: Number(button.dataset.kmh) },
      (car) => `Car at ${fmt(car.speed_kmh)} km/h, throttle ${car.accel_pct} %.`));
  }
  const cancel = $("cancel-btn");
  cancel.addEventListener("click", () => press(cancel, "/api/car/cancel", {},
    () => "Cancel button pressed."));
  const qrButton = $("qr-btn");
  qrButton.addEventListener("click", () => {
    const qr = $("qr");
    const show = qr.hidden;
    if (show && !qr.src) qr.src = "/api/pairing.svg";
    qr.hidden = !show;
    $("qr-hint").hidden = !show;
    qrButton.textContent = show ? "Hide pairing QR" : "Show pairing QR";
  });
  $("camera").addEventListener("error", () => {
    $("camera").hidden = true;
    $("camera-placeholder").hidden = false;
    $("camera-why").textContent = "The camera stream stopped. Reload the page to retry.";
  });
  connect();
});
