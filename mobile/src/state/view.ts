// What the screens show for a given link snapshot. Pure functions, no React, so that the rule
// "a report is shown as current only while the link is live" is tested in one place
// (tests/state/view.test.ts).

import type { LinkSnapshot, LinkStatus } from '../link/DmsLink';
import type { DmsState } from '../protocol/messages';
import { type FirstAidCard, firstAidCard } from './firstAid';

// How long the DMS waits in each step before moving on: protocol/ids.py ALERT_S, VERIFICATION_S.
// The laptop does not send its deadline, so the countdown is this phone's estimate from the
// moment it saw the step begin.
export const ALERT_MS = 1500;
export const VERIFICATION_MS = 2500;

export type Panel = 'unpaired' | 'waiting' | 'stale' | 'monitor' | 'alert' | 'stopping' | 'stopped';

export interface DriveView {
  live: boolean;
  banner: string | null; // shown whenever the screen is not live
  panel: Panel;
  title: string;
  detail: string | null;
  countdownMs: number | null;
  canRespond: boolean;
  responseSent: boolean;
  firstAid: FirstAidCard | null;
}

const STATE_LABEL: Record<DmsState, string> = {
  MONITORING: 'Monitoring',
  SUSPECT: 'Checking: something looks unusual',
  ALERT: 'Alert: asking the driver',
  VERIFICATION: 'Verification: last call before stopping',
  MRM_REQUESTED: 'Stop requested',
  DECELERATING: 'The car is stopping',
  STOPPED: 'The car has stopped',
  DEGRADED: 'Monitoring with a sensor lost',
  OVERRIDE: 'Driver override',
};

const BANNER: Record<LinkStatus, string | null> = {
  unpaired: null,
  live: null,
  connecting: 'Connecting to the laptop. This screen is not live yet.',
  lost: 'CONNECTION LOST. This screen is not live.',
  reconnecting: 'CONNECTION LOST. Reconnecting. This screen is not live.',
  busy: 'Another phone is connected to the laptop. This screen is not live.',
  refused: 'Pairing refused. Scan the QR code on the laptop again.',
};

const CANNOT_CANCEL = 'To cancel, press the button on the console. The phone cannot cancel a stop.';

const base: DriveView = {
  live: false,
  banner: null,
  panel: 'waiting',
  title: '',
  detail: null,
  countdownMs: null,
  canRespond: false,
  responseSent: false,
  firstAid: null,
};

export function driveView(snapshot: LinkSnapshot, now: number): DriveView {
  const { status, dms, answeredChallengeId } = snapshot;
  const live = status === 'live';
  const view: DriveView = { ...base, live, banner: BANNER[status] };

  if (dms === null) {
    if (status === 'unpaired') {
      return { ...view, panel: 'unpaired', title: 'Not paired', detail: 'Pair with the laptop on the Link tab.' };
    }
    return { ...view, panel: 'waiting', title: live ? 'Waiting for the laptop' : 'Not connected' };
  }

  if (!live) {
    // Only the first-aid card survives a lost link: it is advice, and the people in the car
    // may be following it. Everything else is reduced to a clearly labelled last report.
    if (dms.state === 'STOPPED') {
      return {
        ...view,
        panel: 'stopped',
        title: 'Last report: the car has stopped',
        detail: 'Call 190.',
        firstAid: firstAidCard(dms.firstAid),
      };
    }
    return { ...view, panel: 'stale', title: 'Not live', detail: `Last report: ${STATE_LABEL[dms.state]}` };
  }

  switch (dms.state) {
    case 'ALERT':
    case 'VERIFICATION': {
      const first = dms.state === 'ALERT';
      const answered = dms.challengeId !== null && answeredChallengeId === dms.challengeId;
      const total = first ? ALERT_MS : VERIFICATION_MS;
      if (!dms.answer && !answered) {
        // The phone has cancelled too many alerts in a row; the laptop refuses its answers.
        return {
          ...view,
          panel: 'alert',
          title: first ? 'ARE YOU OK?' : 'BRAKE OR STEER NOW OR THE CAR STOPS',
          detail: 'To cancel, brake or steer. The phone can no longer cancel alerts for now.',
          countdownMs: dms.timed ? Math.max(0, total - (now - dms.since)) : null,
        };
      }
      return {
        ...view,
        panel: 'alert',
        title: first ? 'ARE YOU OK?' : 'TAP NOW OR THE CAR STOPS',
        detail: first ? "Tap I'm OK." : "Tap I'm OK now, or the car will stop.",
        countdownMs: dms.timed ? Math.max(0, total - (now - dms.since)) : null,
        canRespond: dms.challengeId !== null && !answered,
        responseSent: answered,
      };
    }
    case 'MRM_REQUESTED':
    case 'DECELERATING':
      return { ...view, panel: 'stopping', title: 'THE CAR IS STOPPING', detail: CANNOT_CANCEL };
    case 'STOPPED':
      return {
        ...view,
        panel: 'stopped',
        title: 'THE CAR HAS STOPPED',
        detail: 'Call 190.',
        firstAid: firstAidCard(dms.firstAid),
      };
    case 'DEGRADED':
      return { ...view, panel: 'monitor', title: 'Monitoring', detail: `Sensor lost: ${dms.lostSensor ?? 'unknown'}` };
    case 'OVERRIDE':
      return { ...view, panel: 'monitor', title: 'Driver override' };
    case 'MONITORING':
    case 'SUSPECT':
      return { ...view, panel: 'monitor', title: 'Monitoring' };
  }
}

// ---------------------------------------------------------------------------------------------

export interface HomeView {
  connection: string;
  live: boolean;
  state: string; // label of the last report, or a dash
  stale: boolean; // true when `state` is a last report, not the current one
  lostSensor: string | null;
  heartRate: null; // the link carries no heart rate or signal quality today (hmi/server.py)
  signalQuality: null;
  hint: string | null;
}

const CERTIFICATE_ERROR = /cert|trust anchor|ssl|handshake/i;

function connectionLabel(status: LinkStatus, host: string | null): string {
  switch (status) {
    case 'unpaired':
      return 'Not paired';
    case 'connecting':
      return `Connecting to ${host ?? 'the laptop'}`;
    case 'live':
      return `Connected to the laptop (${host ?? '?'})`;
    case 'lost':
      return 'Connection lost';
    case 'reconnecting':
      return 'Connection lost, reconnecting';
    case 'busy':
      return 'Another phone is connected to the laptop';
    case 'refused':
      return 'Pairing refused';
  }
}

function hintFor(snapshot: LinkSnapshot): string | null {
  const { status, lastError } = snapshot;
  if (status === 'live' || status === 'unpaired') return null;
  if (status === 'refused') return 'Scan the QR code shown on the laptop again.';
  if (status === 'busy') return 'Close the phone page or the app on the other phone.';
  if (lastError !== null && CERTIFICATE_ERROR.test(lastError)) {
    return "This build of the app does not trust the laptop's certificate. Use the development build made with the laptop's certificate authority.";
  }
  return null;
}

export function homeView(snapshot: LinkSnapshot): HomeView {
  const { status, host, dms } = snapshot;
  const live = status === 'live';
  return {
    connection: connectionLabel(status, host),
    live,
    state: dms === null ? '—' : STATE_LABEL[dms.state],
    stale: dms !== null && !live,
    lostSensor: dms?.lostSensor ?? null,
    heartRate: null,
    signalQuality: null,
    hint: hintFor(snapshot),
  };
}

// ---------------------------------------------------------------------------------------------

const URGENT_STATES: ReadonlySet<DmsState> = new Set([
  'ALERT',
  'VERIFICATION',
  'MRM_REQUESTED',
  'DECELERATING',
  'STOPPED',
]);

/** A live alert or stop: driving mode must be on screen, above any guide or preview. */
export function isUrgent(snapshot: LinkSnapshot): boolean {
  return snapshot.status === 'live' && snapshot.dms !== null && URGENT_STATES.has(snapshot.dms.state);
}
