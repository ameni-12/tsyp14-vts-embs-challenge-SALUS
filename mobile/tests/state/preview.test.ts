import { ANSWER_HOLD_MS, PREVIEW_END_MS, PREVIEW_STEPS, previewAt, previewChallenge } from '../../src/state/preview';
import { driveView } from '../../src/state/view';

describe('preview timeline', () => {
  test('goes MONITORING, SUSPECT, ALERT, VERIFICATION, then stops with the cardiac card', () => {
    const states = PREVIEW_STEPS.map((step) => step.state);
    expect(states).toEqual(['MONITORING', 'SUSPECT', 'ALERT', 'VERIFICATION', 'MRM_REQUESTED', 'DECELERATING', 'STOPPED']);
    const end = previewAt(PREVIEW_END_MS, null);
    expect(end.outcome).toBe('stopped');
    expect(end.snapshot.dms?.firstAid).toBe('C1_CARDIAC');
    expect(driveView(end.snapshot, PREVIEW_END_MS).firstAid?.title).toBe('Possible heart problem');
  });

  test('renders through driveView like a live alert, with the countdown', () => {
    const alert = PREVIEW_STEPS.find((step) => step.state === 'ALERT')!;
    const view = driveView(previewAt(alert.at + 500, null).snapshot, alert.at + 500);
    expect(view.title).toBe('ARE YOU OK?');
    expect(view.canRespond).toBe(true);
    expect(view.countdownMs).toBe(1000);
    expect(view.banner).toBeNull();
  });

  test('an answer shows as sent, then the alert ends and the car carries on', () => {
    const alert = PREVIEW_STEPS.find((step) => step.state === 'ALERT')!;
    const answer = { challengeId: previewChallenge(alert.at, null)!, at: alert.at + 200 };
    const held = previewAt(alert.at + 400, answer);
    expect(driveView(held.snapshot, alert.at + 400).responseSent).toBe(true);
    const after = previewAt(alert.at + 200 + ANSWER_HOLD_MS, answer);
    expect(after.outcome).toBe('answered');
    expect(after.snapshot.dms?.state).toBe('MONITORING');
    expect(previewChallenge(alert.at + 400, answer)).toBeNull();
  });

  test('there is nothing to answer outside the alert and verification steps', () => {
    expect(previewChallenge(0, null)).toBeNull();
    expect(previewChallenge(PREVIEW_END_MS, null)).toBeNull();
  });
});
