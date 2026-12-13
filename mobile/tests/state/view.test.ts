import type { DmsReport, LinkSnapshot, LinkStatus } from '../../src/link/DmsLink';
import { DMS_STATES, type DmsState } from '../../src/protocol/messages';
import { FIRST_AID } from '../../src/state/firstAid';
import { ALERT_MS, VERIFICATION_MS, driveView, homeView } from '../../src/state/view';

const report = (state: DmsState, extra: Partial<DmsReport> = {}): DmsReport => ({
  state,
  challengeId: null,
  firstAid: null,
  lostSensor: null,
  code: null,
  answer: true,
  since: 10_000,
  timed: true,
  ...extra,
});

const snap = (status: LinkStatus, dms: DmsReport | null = null, extra: Partial<LinkSnapshot> = {}): LinkSnapshot => ({
  status,
  host: status === 'unpaired' || status === 'refused' ? null : '192.168.1.20',
  dms,
  answeredChallengeId: null,
  rejectedFrames: 0,
  lastError: null,
  ...extra,
});

const NOT_LIVE: LinkStatus[] = ['connecting', 'lost', 'reconnecting', 'busy', 'refused'];

describe('driving mode: each DMS state while the link is live', () => {
  test('every state the DMS can report has a screen', () => {
    for (const state of DMS_STATES) {
      const view = driveView(snap('live', report(state)), 10_000);
      expect(view.live).toBe(true);
      expect(view.banner).toBeNull();
      expect(view.title.length).toBeGreaterThan(0);
    }
  });

  test.each(['MONITORING', 'SUSPECT'] as const)('%s shows calm monitoring', (state) => {
    expect(driveView(snap('live', report(state)), 10_000)).toMatchObject({
      panel: 'monitor',
      title: 'Monitoring',
      canRespond: false,
      countdownMs: null,
      firstAid: null,
    });
  });

  test('ALERT asks the driver and offers the answer', () => {
    const view = driveView(snap('live', report('ALERT', { challengeId: 4 })), 10_000);
    expect(view).toMatchObject({ panel: 'alert', title: 'ARE YOU OK?', canRespond: true, responseSent: false });
  });

  test('VERIFICATION warns that the car will stop', () => {
    const view = driveView(snap('live', report('VERIFICATION', { challengeId: 4 })), 10_000);
    expect(view).toMatchObject({ panel: 'alert', title: 'TAP NOW OR THE CAR STOPS', canRespond: true });
  });

  test('ALERT counts down from 1.5 s', () => {
    const dms = report('ALERT', { challengeId: 4, since: 10_000 });
    expect(ALERT_MS).toBe(1500);
    expect(driveView(snap('live', dms), 10_000).countdownMs).toBe(1500);
    expect(driveView(snap('live', dms), 10_400).countdownMs).toBe(1100);
  });

  test('VERIFICATION counts down from 2.5 s', () => {
    const dms = report('VERIFICATION', { challengeId: 4, since: 10_000 });
    expect(VERIFICATION_MS).toBe(2500);
    expect(driveView(snap('live', dms), 11_000).countdownMs).toBe(1500);
  });

  test('the countdown stops at zero', () => {
    const dms = report('ALERT', { challengeId: 4, since: 10_000 });
    expect(driveView(snap('live', dms), 99_000).countdownMs).toBe(0);
  });

  test('shows no countdown when the start of the alert was not seen', () => {
    const dms = report('ALERT', { challengeId: 4, timed: false });
    const view = driveView(snap('live', dms), 10_000);
    expect(view.countdownMs).toBeNull();
    expect(view.canRespond).toBe(true);
  });

  test('once answered, the button is replaced by a confirmation', () => {
    const view = driveView(
      snap('live', report('ALERT', { challengeId: 4 }), { answeredChallengeId: 4 }),
      10_000,
    );
    expect(view).toMatchObject({ canRespond: false, responseSent: true });
  });

  test('an answer to an older challenge does not hide the button', () => {
    const view = driveView(
      snap('live', report('ALERT', { challengeId: 5 }), { answeredChallengeId: 4 }),
      10_000,
    );
    expect(view).toMatchObject({ canRespond: true, responseSent: false });
  });

  test('past the answer budget, the button gives way to "brake or steer"', () => {
    const view = driveView(snap('live', report('ALERT', { challengeId: 6, answer: false })), 10_000);
    expect(view).toMatchObject({ panel: 'alert', canRespond: false, responseSent: false });
    expect(view.detail).toContain('brake or steer');
  });

  test('an alert without a challenge id cannot be answered', () => {
    expect(driveView(snap('live', report('ALERT')), 10_000).canRespond).toBe(false);
  });

  test.each(['MRM_REQUESTED', 'DECELERATING'] as const)(
    '%s says the car is stopping and that only the console button cancels',
    (state) => {
      const view = driveView(snap('live', report(state, { challengeId: 4 })), 10_000);
      expect(view).toMatchObject({ panel: 'stopping', canRespond: false, countdownMs: null });
      expect(view.detail).toContain('button on the console');
    },
  );

  test.each(['C1_CARDIAC', 'C2_SEIZURE', 'C3_UNCERTAIN'] as const)(
    'STOPPED shows the first-aid card for %s',
    (kind) => {
      const view = driveView(snap('live', report('STOPPED', { firstAid: kind })), 10_000);
      expect(view.panel).toBe('stopped');
      expect(view.firstAid).toBe(FIRST_AID[kind]);
      expect(view.canRespond).toBe(false);
    },
  );

  test.each([null, 'C0_NORMAL'] as const)('STOPPED with class %s shows the general card', (kind) => {
    const view = driveView(snap('live', report('STOPPED', { firstAid: kind })), 10_000);
    expect(view.firstAid).toBe(FIRST_AID.C3_UNCERTAIN);
  });

  test('DEGRADED names the lost sensor', () => {
    const view = driveView(snap('live', report('DEGRADED', { lostSensor: 'webcam' })), 10_000);
    expect(view).toMatchObject({ panel: 'monitor', detail: 'Sensor lost: webcam' });
  });

  test('DEGRADED without a name says the sensor is unknown', () => {
    expect(driveView(snap('live', report('DEGRADED')), 10_000).detail).toBe('Sensor lost: unknown');
  });

  test('OVERRIDE says the driver has taken over', () => {
    expect(driveView(snap('live', report('OVERRIDE')), 10_000)).toMatchObject({
      panel: 'monitor',
      title: 'Driver override',
    });
  });
});

describe('driving mode: when the link is not live', () => {
  test('unpaired asks to pair', () => {
    expect(driveView(snap('unpaired'), 0)).toMatchObject({ live: false, panel: 'unpaired', canRespond: false });
  });

  test('live but nothing reported yet shows waiting, not a state', () => {
    expect(driveView(snap('live'), 0)).toMatchObject({ live: true, panel: 'waiting' });
  });

  test.each(NOT_LIVE)('%s shows a banner and is not live', (status) => {
    const view = driveView(snap(status, report('MONITORING')), 10_000);
    expect(view.live).toBe(false);
    expect(view.banner).not.toBeNull();
  });

  test.each(NOT_LIVE)('%s never offers the answer button or a countdown', (status) => {
    const view = driveView(snap(status, report('ALERT', { challengeId: 4 })), 10_000);
    expect(view.canRespond).toBe(false);
    expect(view.countdownMs).toBeNull();
  });

  test.each(NOT_LIVE)('%s with no earlier report shows waiting', (status) => {
    expect(driveView(snap(status), 0).panel).toBe('waiting');
  });

  test('a lost link says so in plain words', () => {
    expect(driveView(snap('lost', report('MONITORING')), 0).banner).toContain('CONNECTION LOST');
  });

  test('the first-aid card stays on screen if the link drops after the stop', () => {
    const view = driveView(snap('lost', report('STOPPED', { firstAid: 'C1_CARDIAC' })), 0);
    expect(view.panel).toBe('stopped');
    expect(view.firstAid).toBe(FIRST_AID.C1_CARDIAC);
    expect(view.banner).not.toBeNull();
  });

  test('a calm last report is not shown as "Monitoring" once the link is lost', () => {
    const view = driveView(snap('lost', report('MONITORING')), 0);
    expect(view.title).not.toBe('Monitoring');
    expect(view.detail).toContain('Last report');
  });
});

describe('home screen', () => {
  test('live link shows the state as current', () => {
    expect(homeView(snap('live', report('MONITORING')))).toMatchObject({
      connection: 'Connected to the laptop (192.168.1.20)',
      live: true,
      state: 'Monitoring',
      stale: false,
    });
  });

  test.each(DMS_STATES)('has a label for %s', (state) => {
    expect(homeView(snap('live', report(state))).state.length).toBeGreaterThan(0);
  });

  test.each(NOT_LIVE)('%s marks the last report as stale', (status) => {
    expect(homeView(snap(status, report('MONITORING')))).toMatchObject({ live: false, stale: true });
  });

  test('no report yet shows a dash, not a guessed state', () => {
    expect(homeView(snap('live'))).toMatchObject({ state: '—', stale: false });
    expect(homeView(snap('unpaired'))).toMatchObject({ connection: 'Not paired', state: '—' });
  });

  test('a lost sensor is named', () => {
    expect(homeView(snap('live', report('DEGRADED', { lostSensor: 'ppg' }))).lostSensor).toBe('ppg');
  });

  test('says honestly that the link carries no heart rate or signal quality', () => {
    const view = homeView(snap('live', report('MONITORING')));
    expect(view.heartRate).toBeNull();
    expect(view.signalQuality).toBeNull();
  });

  test('explains an untrusted certificate instead of a bare failure', () => {
    const view = homeView(
      snap('reconnecting', null, { lastError: 'java.security.cert.CertPathValidatorException: Trust anchor for certification path not found.' }),
    );
    expect(view.hint).toContain('certificate');
  });

  test('explains a refused pairing', () => {
    expect(homeView(snap('refused')).hint).toContain('QR code');
  });

  test('has no hint while everything works', () => {
    expect(homeView(snap('live', report('MONITORING'))).hint).toBeNull();
  });
});
