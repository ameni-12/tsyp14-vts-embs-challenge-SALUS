// SALUS phone page. Plain JavaScript, no external requests.
// Jobs: pulse and motion sensor, alert channel, and the "I'm OK" answer to a challenge.
// The phone cannot cancel a stop: that is the wired button on the console.
// Only numbers leave the phone. Camera frames are reduced to one mean red value each and the
// pixels are dropped at once; no image is ever sent or stored.
"use strict";

const BATCH_MS = 250; // about four batches a second
const PING_MS = 500;
const LOST_MS = 1000; // banner after 1 s without any message from the laptop
const MAX_BATCH = 512;
const TOKEN_RE = /^[A-Za-z0-9_-]{22,128}$/;
const $ = (id) => document.getElementById(id);

// First-aid cards. Wording shortened from St John Ambulance (UK) first-aid advice:
//   CPR:               https://www.sja.org.uk/first-aid-advice/cpr/
//   Seizures:          https://www.sja.org.uk/first-aid-advice/seizure/
//   Recovery position: https://www.sja.org.uk/first-aid-advice/recovery-position/
// Emergency numbers for Tunisia (190 SAMU, 198 civil protection) checked against the UK
// government travel advice: https://www.gov.uk/foreign-travel-advice/tunisia/getting-help
// NEEDS REVIEW BY A CLINICIAN before any use beyond the prototype demonstration.
const FIRST_AID = {
  C1_CARDIAC: {
    title: "Possible heart problem",
    steps: [
      "Call 190 now. Put the phone on speaker.",
      "If they are not breathing normally, lay them on their back on a firm surface.",
      "Push hard and fast in the centre of the chest: 5 to 6 cm deep, 100 to 120 a minute.",
      "Do not stop until help arrives or they start breathing normally.",
    ],
  },
  C2_SEIZURE: {
    title: "Possible seizure",
    steps: [
      "Protect the head: put something soft under it. Loosen tight clothing at the neck.",
      "Do not hold them down. Do not put anything in their mouth.",
      "When the jerking stops, check breathing. If breathing, put them in the recovery position.",
      "Call 190. Note how long the seizure lasted.",
    ],
  },
  C3_UNCERTAIN: {
    title: "Driver unwell",
    steps: [
      "Call 190 now. Put the phone on speaker.",
      "Check breathing: look, listen and feel for up to 10 seconds.",
      "Not breathing normally: push hard and fast in the centre of the chest, 100 to 120 a minute.",
      "Breathing: put them in the recovery position and keep checking until help arrives.",
    ],
  },
};
const AID_SOURCE = "Adapted from St John Ambulance first-aid advice. Not reviewed by a clinician.";

const SPEECH = {
  ALERT: "Are you OK? Tap I'm OK.",
  VERIFICATION: "Are you OK? Tap I'm OK now, or the car will stop.",
};

// ---------------------------------------------------------------------------------------------
// Pairing: the token comes in the URL fragment (never sent to the server by the browser),
// is kept for this tab only, and is removed from the address bar at once.

function takeToken() {
  const fromHash = location.hash.slice(1);
  if (fromHash) history.replaceState(null, "", location.pathname + location.search);
  if (TOKEN_RE.test(fromHash)) {
    sessionStorage.setItem("cg-token", fromHash);
    return fromHash;
  }
  const kept = sessionStorage.getItem("cg-token");
  return kept && TOKEN_RE.test(kept) ? kept : null;
}

const state = {
  token: takeToken(),
  ws: null,
  lastHeard: 0,
  paired: false,
  retryMs: 1000,
  current: "MONITORING",
  challenge: null,
  answered: null,
  started: false,
};

function send(message) {
  if (state.ws && state.ws.readyState === WebSocket.OPEN && state.paired) {
    state.ws.send(JSON.stringify(message));
    return true;
  }
  return false;
}

function connect() {
  if (!state.token) {
    $("pair-status").textContent = "Not paired: scan the QR code shown on the laptop.";
    return;
  }
  const url = new URL("/ws", location.href); // same origin only
  url.protocol = "wss:";
  url.hash = "";
  const ws = new WebSocket(url);
  state.ws = ws;
  state.paired = false;
  $("pair-status").textContent = "Connecting…";
  ws.addEventListener("open", () => ws.send(JSON.stringify({ type: "hello", token: state.token })));
  ws.addEventListener("message", (event) => {
    state.lastHeard = performance.now();
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (message.type === "paired") {
      state.paired = true;
      state.retryMs = 1000;
      $("pair-status").textContent = "Paired with the laptop.";
    } else if (message.type === "state") {
      showState(message);
    }
  });
  ws.addEventListener("close", (event) => {
    state.paired = false;
    if (event.code === 1008) {
      sessionStorage.removeItem("cg-token");
      state.token = null;
      $("pair-status").textContent = "Pairing refused: scan the QR code on the laptop again.";
      return;
    }
    if (event.code === 4409) {
      $("pair-status").textContent = "Another phone is already connected. Retrying…";
    }
    setTimeout(connect, state.retryMs);
    state.retryMs = Math.min(state.retryMs * 2, 5000);
  });
}

setInterval(() => send({ type: "ping" }), PING_MS);
setInterval(() => {
  const lost = performance.now() - state.lastHeard > LOST_MS;
  $("lost").hidden = !lost;
}, 200);

// ---------------------------------------------------------------------------------------------
// Alerts.

let audio = null;
let alarm = null;
let vibrateTimer = null;

function unlockAudio() {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return;
  if (!audio) audio = new Ctx();
  if (audio.state === "suspended") audio.resume();
}

function startAlarm() {
  if (!audio || alarm) return;
  const osc = audio.createOscillator();
  const gain = audio.createGain();
  osc.type = "square";
  gain.gain.value = 0.4;
  osc.connect(gain).connect(audio.destination);
  const t0 = audio.currentTime;
  for (let i = 0; i < 120; i++) { // two-tone siren for about a minute
    osc.frequency.setValueAtTime(i % 2 ? 660 : 880, t0 + i * 0.5);
  }
  osc.start();
  osc.stop(t0 + 60);
  alarm = osc;
}

function stopAlarm() {
  if (alarm) {
    try { alarm.stop(); } catch { /* already stopped */ }
    alarm = null;
  }
  if (vibrateTimer) {
    clearInterval(vibrateTimer);
    vibrateTimer = null;
  }
  if (navigator.vibrate) navigator.vibrate(0);
}

function startVibration() {
  if (!navigator.vibrate || vibrateTimer) return;
  const buzz = () => navigator.vibrate([500, 200, 500, 200, 500]);
  buzz();
  vibrateTimer = setInterval(buzz, 2200);
}

function speak(text) {
  if (!("speechSynthesis" in window)) return;
  speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.rate = 1.0;
  utterance.volume = 1.0;
  speechSynthesis.speak(utterance);
}

function showPanel(id, bodyClass) {
  for (const panel of ["setup", "monitor", "alert", "stopping", "stopped"]) {
    $(panel).hidden = panel !== id;
  }
  document.body.className = bodyClass;
}

function showFirstAid(kind) {
  const card = FIRST_AID[kind] || FIRST_AID.C3_UNCERTAIN;
  $("aid-title").textContent = card.title;
  const list = $("aid-steps");
  list.replaceChildren(...card.steps.map((step) => {
    const item = document.createElement("li");
    item.textContent = step;
    return item;
  }));
  $("aid-source").textContent = AID_SOURCE;
}

function showState(message) {
  const name = String(message.state);
  const changed = name !== state.current || message.challenge_id !== state.challenge;
  state.current = name;
  state.challenge = Number.isInteger(message.challenge_id) ? message.challenge_id : null;

  if (name === "ALERT" || name === "VERIFICATION") {
    showPanel("alert", "alert");
    $("alert-title").textContent = name === "ALERT" ? "ARE YOU OK?" : "TAP NOW OR THE CAR STOPS";
    const answered = state.answered !== null && state.answered === state.challenge;
    // answer === false: the phone has cancelled too many alerts in a row; the laptop refuses
    // its answers and only braking or steering cancels.
    const blocked = message.answer === false && !answered;
    $("ok").hidden = answered || blocked;
    $("ok-sent").hidden = !answered;
    $("alert-text").textContent = blocked
      ? "To cancel, brake or steer. The phone can no longer cancel alerts for now."
      : "Tap the button below.";
    if (changed && !answered) {
      startAlarm();
      startVibration();
      speak(SPEECH[name]);
    }
    return;
  }
  stopAlarm();
  if (name === "MRM_REQUESTED" || name === "DECELERATING") {
    showPanel("stopping", "stopping");
    if (changed) speak("The car is stopping. To cancel, press the button on the console.");
  } else if (name === "STOPPED") {
    showFirstAid(message.first_aid);
    showPanel("stopped", "stopped");
    if (changed) speak("The car has stopped. Call 190. Follow the steps on the screen.");
  } else {
    showPanel(state.started ? "monitor" : "setup", "calm");
    $("monitor-title").textContent = name === "OVERRIDE" ? "Driver override" : "Monitoring";
    const lost = name === "DEGRADED";
    $("degraded").hidden = !lost;
    if (lost) {
      $("degraded").textContent = "Sensor lost: " + String(message.lost_sensor || "unknown");
    }
  }
}

$("ok").addEventListener("click", () => {
  if (state.challenge === null) return;
  if (send({ type: "response", challenge_id: state.challenge })) {
    state.answered = state.challenge;
    stopAlarm();
    if ("speechSynthesis" in window) speechSynthesis.cancel();
    $("ok").hidden = true;
    $("ok-sent").hidden = false;
  }
});

// ---------------------------------------------------------------------------------------------
// Sensors.

const ppg = { values: [], times: [] };
const imu = { ax: [], ay: [], az: [], gx: [], gy: [], gz: [], gyro: true, interval: 0 };
const round4 = (v) => Math.round(v * 1e4) / 1e4;

function rateFrom(times) {
  if (times.length < 2) return 30;
  const span = (times[times.length - 1] - times[0]) / 1000;
  const fs = span > 0 ? (times.length - 1) / span : 30;
  return Math.min(1000, Math.max(1, round4(fs)));
}

async function startCamera() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    $("ppg-status").textContent = "camera not available";
    return;
  }
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: false,
      video: {
        facingMode: { ideal: "environment" },
        width: { ideal: 160 },
        height: { ideal: 120 },
        frameRate: { ideal: 30 },
      },
    });
  } catch (error) {
    $("ppg-status").textContent = "camera refused (" + error.name + ")";
    return;
  }
  const track = stream.getVideoTracks()[0];
  await enableTorch(track);
  const video = $("cam");
  video.srcObject = stream;
  await video.play().catch(() => {});
  const canvas = $("frame");
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  const onFrame = () => {
    if (video.readyState >= 2) {
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      let red = 0;
      let green = 0;
      for (let i = 0; i < pixels.length; i += 4) {
        red += pixels[i];
        green += pixels[i + 1];
      }
      const n = pixels.length / 4;
      ppg.values.push(round4(red / n));
      ppg.times.push(performance.now());
      const finger = red / n > 100 && red > 2 * green; // fingertip over the lens glows red
      $("ppg-status").textContent = finger ? "fingertip detected" : "place a fingertip on the camera";
    }
    schedule();
  };
  const schedule = () => {
    if (video.requestVideoFrameCallback) video.requestVideoFrameCallback(onFrame);
    else requestAnimationFrame(onFrame);
  };
  track.addEventListener("ended", () => { $("ppg-status").textContent = "camera stopped"; });
  schedule();
}

async function enableTorch(track) {
  const caps = track.getCapabilities ? track.getCapabilities() : {};
  if (!caps.torch) {
    $("torch-status").textContent = "torch not supported: use daylight or a bright light";
    return;
  }
  try {
    await track.applyConstraints({ advanced: [{ torch: true }] });
    $("torch-status").textContent = "on";
  } catch (error) {
    $("torch-status").textContent = "torch failed (" + error.name + ")";
  }
}

async function startMotion() {
  if (!("DeviceMotionEvent" in window)) {
    $("imu-status").textContent = "not available";
    return;
  }
  if (typeof DeviceMotionEvent.requestPermission === "function") { // iOS asks the user
    try {
      const answer = await DeviceMotionEvent.requestPermission();
      if (answer !== "granted") {
        $("imu-status").textContent = "permission refused";
        return;
      }
    } catch (error) {
      $("imu-status").textContent = "permission error (" + error.name + ")";
      return;
    }
  }
  $("imu-status").textContent = "waiting for data";
  window.addEventListener("devicemotion", (event) => {
    const a = event.accelerationIncludingGravity;
    if (!a || a.x === null || a.y === null || a.z === null) return;
    if (imu.ax.length >= MAX_BATCH) return;
    imu.ax.push(round4(a.x));
    imu.ay.push(round4(a.y));
    imu.az.push(round4(a.z));
    const r = event.rotationRate; // degrees per second; the server expects rad/s
    if (r && r.alpha !== null && r.beta !== null && r.gamma !== null) {
      const k = Math.PI / 180;
      imu.gx.push(round4(r.beta * k));
      imu.gy.push(round4(r.gamma * k));
      imu.gz.push(round4(r.alpha * k));
    } else {
      imu.gyro = false;
    }
    if (event.interval > 0) imu.interval = event.interval; // milliseconds
  });
}

function flush() {
  if (ppg.values.length > 0) {
    const red = ppg.values.splice(0, MAX_BATCH);
    const times = ppg.times.splice(0, red.length);
    send({ type: "ppg", fs: rateFrom(times), red });
    ppg.values.length = 0;
    ppg.times.length = 0;
  }
  if (imu.ax.length > 0) {
    const fs = imu.interval > 0 ? Math.min(1000, Math.max(1, round4(1000 / imu.interval))) : 60;
    const message = { type: "imu", fs, ax: imu.ax, ay: imu.ay, az: imu.az };
    if (imu.gyro && imu.gx.length === imu.ax.length) {
      message.gx = imu.gx;
      message.gy = imu.gy;
      message.gz = imu.gz;
    }
    send(message);
    $("imu-status").textContent = "on, " + Math.round(fs) + " Hz";
    for (const key of ["ax", "ay", "az", "gx", "gy", "gz"]) imu[key] = [];
    imu.gyro = true;
  }
}
setInterval(flush, BATCH_MS);

// ---------------------------------------------------------------------------------------------
// Screen wake lock, re-taken whenever the page becomes visible again.

let wakeLock = null;
async function keepAwake() {
  if (!("wakeLock" in navigator)) {
    $("wake-status").textContent = "not supported: set screen timeout to maximum";
    return;
  }
  try {
    wakeLock = await navigator.wakeLock.request("screen");
    $("wake-status").textContent = "screen stays on";
    wakeLock.addEventListener("release", () => { $("wake-status").textContent = "released"; });
  } catch (error) {
    $("wake-status").textContent = "refused (" + error.name + ")";
  }
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && state.started) keepAwake();
});

// One tap starts everything that needs a user gesture: sound, motion permission, camera.
$("start").addEventListener("click", async () => {
  unlockAudio();
  state.started = true;
  showPanel("monitor", "calm");
  await startMotion();
  await startCamera();
  await keepAwake();
});

connect();
