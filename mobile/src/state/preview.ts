// "Preview the alert": a scripted, offline run of an alert through the same driving-screen
// rendering. Pure functions over a local clock; nothing here knows about the link to the
// laptop, so a preview can never send anything to it (tests/state/preview.test.ts).

import type { LinkSnapshot } from '../link/DmsLink';
import type { DmsState, FirstAidKind } from '../protocol/messages';

export interface PreviewStep {
  at: number; // ms from the start of the preview
  state: DmsState;
  challengeId: number | null;
  firstAid: FirstAidKind | null;
  note: string; // what is happening, for whoever is watching the preview
}

export const PREVIEW_STEPS: readonly PreviewStep[] = [
  { at: 0, state: 'MONITORING', challengeId: null, firstAid: null, note: 'Normal driving. SALUS watches quietly.' },
  {
    at: 2500,
    state: 'SUSPECT',
    challengeId: null,
    firstAid: null,
    note: 'A sensor shows something unusual. SALUS checks the other sensors before saying anything.',
  },
  {
    at: 5000,
    state: 'ALERT',
    challengeId: 1,
    firstAid: null,
    note: 'Several signs agree: SALUS asks the driver. Tap I\'M OK to see what an answer does.',
  },
  {
    at: 6500,
    state: 'VERIFICATION',
    challengeId: 2,
    firstAid: null,
    note: 'No answer: one last call before the car stops.',
  },
  {
    at: 9000,
    state: 'MRM_REQUESTED',
    challengeId: null,
    firstAid: null,
    note: 'Still no answer: SALUS asks the car to stop.',
  },
  {
    at: 10000,
    state: 'DECELERATING',
    challengeId: null,
    firstAid: null,
    note: 'The car slows down and stops by itself.',
  },
  {
    at: 15000,
    state: 'STOPPED',
    challengeId: null,
    firstAid: 'C1_CARDIAC',
    note: 'Stopped. The phone shows first-aid steps for the likely cause (here: a heart problem).',
  },
];

export const PREVIEW_END_MS = PREVIEW_STEPS[PREVIEW_STEPS.length - 1].at;
export const ANSWER_HOLD_MS = 1500; // "answer sent" stays this long before monitoring resumes

export interface PreviewAnswer {
  challengeId: number;
  at: number;
}

export interface PreviewFrame {
  snapshot: LinkSnapshot; // shaped like a live link so driveView renders it unchanged
  note: string;
  outcome: 'running' | 'stopped' | 'answered';
}

function stepAt(elapsed: number): PreviewStep {
  let current = PREVIEW_STEPS[0];
  for (const step of PREVIEW_STEPS) if (step.at <= elapsed) current = step;
  return current;
}

function snapshotOf(step: PreviewStep, since: number, answeredChallengeId: number | null): LinkSnapshot {
  return {
    status: 'live',
    host: null,
    answeredChallengeId,
    rejectedFrames: 0,
    lastError: null,
    dms: {
      state: step.state,
      challengeId: step.challengeId,
      firstAid: step.firstAid,
      lostSensor: null,
      code: null,
      answer: true,
      since,
      timed: true,
    },
  };
}

/** What the preview shows `elapsed` ms after it started, given the driver's answer (if any). */
export function previewAt(elapsed: number, answer: PreviewAnswer | null): PreviewFrame {
  if (answer !== null) {
    if (elapsed - answer.at < ANSWER_HOLD_MS) {
      const step = stepAt(answer.at);
      return { snapshot: snapshotOf(step, step.at, answer.challengeId), note: 'Answer received.', outcome: 'running' };
    }
    return {
      snapshot: snapshotOf(PREVIEW_STEPS[0], answer.at + ANSWER_HOLD_MS, null),
      note: 'The driver answered, so the alert ends and the car carries on. In the car, this answer is the only thing the phone sends.',
      outcome: 'answered',
    };
  }
  const step = stepAt(elapsed);
  return {
    snapshot: snapshotOf(step, step.at, null),
    note: step.note,
    outcome: elapsed >= PREVIEW_END_MS ? 'stopped' : 'running',
  };
}

/** The challenge the driver may answer at `elapsed`, or null if there is none. */
export function previewChallenge(elapsed: number, answer: PreviewAnswer | null): number | null {
  if (answer !== null) return null;
  return stepAt(elapsed).challengeId;
}
