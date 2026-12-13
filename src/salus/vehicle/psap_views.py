"""What the dispatcher sees: incident JSON for the live board and the server-rendered first page.

The first page already lists every incident (it works with scripts off and is what the tests
read); psap.js then takes over and redraws from /api/stream. Every value from a report is
escaped here or set with textContent in the browser: nothing from a car ever becomes markup.
"""

import html
from datetime import UTC, datetime

from salus.protocol.ids import EventClass
from salus.protocol.sealed import NOT_MEASURED, EcgRhythm, EmergencyInfo
from salus.vehicle.psap_store import REPORTED_CLASSES, Board, Incident

_RHYTHM = {
    EcgRhythm.NORMAL_BEATS: "mostly normal beats",
    EcgRhythm.FREQUENT_VENTRICULAR: "frequent ventricular beats",
    EcgRhythm.NO_BEATS: "no beats for several seconds",
}

GUIDANCE = {
    EventClass.C1_CARDIAC: {
        "label": "Suspected cardiac event",
        "meaning": "The heart sensors and an unresponsive driver point to a cardiac emergency, "
                   "possibly cardiac arrest. The car has stopped itself on the hard shoulder.",
        "first_aid": [
            "Make the scene safe: hazard lights are on, keep bystanders off the traffic lane.",
            "Check response: tap the shoulders and shout. Check breathing for 10 seconds.",
            ("Not breathing normally: start CPR now. 30 chest compressions, hard and fast "
            "(100-120 per minute, 5-6 cm deep), centre of the chest."),
            ("Send someone for an AED (defibrillator) and switch it on as soon as it arrives; "
            "follow its voice prompts."),
            "Keep going until help arrives or the person breathes normally.",
        ],
    },
    EventClass.C2_SEIZURE: {
        "label": "Suspected seizure",
        "meaning": "Motion and responsiveness sensors point to a seizure. The car has stopped "
                   "itself; the driver may be convulsing or confused.",
        "first_aid": [
            "Do not restrain the person and put nothing in their mouth.",
            ("Time the seizure from now. Over 5 minutes, or a second seizure: tell the "
            "dispatcher at once."),
            ("Protect the head (something soft) and move hard objects away; if safe, recline "
            "the seat or loosen the belt."),
            ("When the shaking stops, turn the person on their side (recovery position) and "
            "check breathing."),
            "Stay with them: confusion after a seizure is normal.",
        ],
    },
    EventClass.C3_UNCERTAIN: {
        "label": "Driver unresponsive, cause uncertain",
        "meaning": "The driver stopped responding but the sensors do not agree on a cause. "
                   "Treat as a medical emergency until a person has checked.",
        "first_aid": [
            "Make the scene safe, then check responsiveness: speak loudly, tap the shoulders.",
            "Check breathing for 10 seconds.",
            "Not breathing normally: start CPR and send for an AED.",
            ("Breathing but not responding: keep the airway open (head tilt), recovery "
            "position if they can be moved safely."),
            "Responds: keep them still and talking, note any symptoms for the crew.",
        ],
    },
}


def vitals(info: EmergencyInfo) -> dict[str, str | None]:
    """Readings at the stop, each as plain words; None when not measured."""
    ecg = None
    if info.ecg_bpm or info.ecg_ventricular_pct != NOT_MEASURED:
        ecg = f"ECG {info.ecg_bpm} bpm" if info.ecg_bpm else "ECG no beats"
        if info.ecg_ventricular_pct != NOT_MEASURED:
            ecg += f", ventricular beats {info.ecg_ventricular_pct} % (30 s)"
    rhythm = _RHYTHM.get(info.ecg_rhythm)
    if info.breaths_per_min == 0:
        breathing = "no breathing"
    elif info.breaths_per_min != NOT_MEASURED:
        breathing = f"breathing {info.breaths_per_min} /min"
    else:
        breathing = None
    return {
        "pulse": f"pulse {info.pulse_bpm} bpm" if info.pulse_bpm else "no pulse measured",
        "irregular": (f"irregular rhythm {info.pulse_irregular_pct} %"
                      if info.pulse_irregular_pct != NOT_MEASURED else None),
        "ecg": ecg,
        "ecg_rhythm": f"ECG model: {rhythm}" if rhythm else None,
        "breathing": breathing,
    }


def vitals_line(info: EmergencyInfo) -> str:
    parts = [v for v in vitals(info).values() if v]
    if info.vitals_simulated:
        parts.append("SIMULATED (demo)")
    return "; ".join(parts)


def _utc(unix: float) -> str:
    return datetime.fromtimestamp(unix, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def incident_json(incident: Incident) -> dict:
    info = incident.info
    guidance = GUIDANCE.get(info.event_class, GUIDANCE[EventClass.C3_UNCERTAIN])
    return {
        "id": incident.id,
        "status": incident.status.value,
        "received_unix": incident.received_unix,
        "event_unix": info.unix_time,
        "event_id": info.event_id,
        "class": info.event_class.name,
        "confidence_pct": info.confidence_pct,
        "families": sorted(f.name for f in info.families),
        "lat_deg": info.lat_deg,
        "lon_deg": info.lon_deg,
        "speed_kmh": info.speed_kmh,
        "occupants": info.occupants,
        "simulated": info.vitals_simulated,
        "vitals": vitals(info),
        "vitals_line": vitals_line(info),
        "guidance": guidance,
        "log": [{"unix": a.unix, "operator": a.operator, "status": a.status.value}
                for a in incident.log],
    }


def snapshot(board: Board, now: float, watchers: int) -> dict:
    return {
        "server_unix": now,
        "version": board.version,
        "watchers": watchers,
        "kpis": board.kpis(),
        "incidents": [incident_json(i) for i in board.newest_first()],
    }


_CLASS_CSS = {EventClass.C1_CARDIAC: "c1", EventClass.C2_SEIZURE: "c2"}
_KPI_LABEL = {EventClass.C1_CARDIAC: "Cardiac", EventClass.C2_SEIZURE: "Seizure",
              EventClass.C3_UNCERTAIN: "Uncertain"}


def _card(incident: Incident) -> str:
    info = incident.info
    e = html.escape
    cls = _CLASS_CSS.get(info.event_class, "c3")
    families = ", ".join(sorted(f.name for f in info.families)) or "-"
    sim = ' <span class="sim">SIMULATED (demo)</span>' if info.vitals_simulated else ""
    return (
        f'<li class="card {cls} st-{incident.status.value}" data-id="{incident.id}">'
        f'<div class="card-top"><span class="cls">{e(info.event_class.name)}</span>'
        f'<span class="status">{e(incident.status.value)}</span></div>'
        f'<div class="card-mid"><span>#{incident.id} &middot; event {info.event_id}</span>'
        f"<span>{info.confidence_pct} % confidence</span>"
        f"<span>received {e(_utc(incident.received_unix))}</span></div>"
        f'<div class="card-sub">{e(families)} &middot; {info.lat_deg:.5f}, {info.lon_deg:.5f}'
        f" &middot; {info.speed_kmh} km/h &middot; {info.occupants} occupant(s)</div>"
        f'<div class="card-vitals">{e(vitals_line(info).replace("; SIMULATED (demo)", ""))}'
        f"{sim}</div></li>"
    )


def page(board: Board) -> str:
    kpis = board.kpis()
    by_class = "".join(
        f'<span class="pill {_CLASS_CSS.get(c, "c3")}">{_KPI_LABEL[c]} '
        f'<b>{kpis["by_class"][c.name]}</b></span>' for c in REPORTED_CLASSES)
    incidents = board.newest_first()
    feed = ("".join(_card(i) for i in incidents) if incidents
            else '<li class="empty">No reports yet. Waiting for vehicles.</li>')
    return _PAGE.format(open=kpis["open"], by_class=by_class, rejected=kpis["rejected"],
                        feed=feed)


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SALUS emergency centre (mock)</title>
<link rel="stylesheet" href="/static/psap.css">
<script src="/static/psap.js" defer></script>
</head><body>
<header class="bar">
  <div class="brand"><span class="logo">+</span><div><h1>SALUS Emergency Centre</h1>
    <p>Dispatcher console &middot; mock PSAP &middot; sealed reports only</p></div></div>
  <div class="live" id="live"><span class="dot"></span><span id="live-text">static page</span>
    <span id="watchers"></span></div>
  <form class="who" id="who"><label for="operator">Operator</label>
    <input id="operator" maxlength="40" autocomplete="nickname" placeholder="your name">
    <button type="button" id="chime" class="ghost" aria-pressed="false">Chime off</button>
  </form>
</header>
<section class="kpis" id="kpis" aria-label="Overview">
  <div class="kpi"><span class="k-label">Open incidents</span><b id="k-open">{open}</b></div>
  <div class="kpi wide"><span class="k-label">Open by class</span>
    <div id="k-class">{by_class}</div></div>
  <div class="kpi"><span class="k-label">Awaiting acknowledge</span><b id="k-unack">-</b></div>
  <div class="kpi"><span class="k-label">Mean time to acknowledge</span>
    <b id="k-mtta">-</b></div>
  <div class="kpi"><span class="k-label">Reports rejected</span><b id="k-rej">{rejected}</b>
    <span class="k-note">bad, forged or replayed</span></div>
</section>
<main class="grid">
  <section class="feed-col" aria-label="Live incident feed"><h2>Live incidents
    <small>newest first</small></h2><ul class="feed" id="feed">{feed}</ul></section>
  <section class="detail" id="detail" aria-live="polite">
    <p class="hint">Select an incident to see guidance, readings and the map.</p></section>
</main>
<footer>Readings at the stop are sensor readings, not a diagnosis. Local demo: dispatchers
identify by name only; a real emergency centre needs single sign-on and audited accounts.
</footer>
</body></html>
"""
