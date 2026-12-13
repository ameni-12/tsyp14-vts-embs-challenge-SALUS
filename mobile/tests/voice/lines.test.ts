import type { DmsReport, LinkSnapshot, LinkStatus } from '../../src/link/DmsLink';
import type { DmsState } from '../../src/protocol/messages';
import { FRESH, LINES, lineText, lostSensorLine, nextCue, type VoiceMemory } from '../../src/voice/lines';

function snap(
  state: DmsState | null,
  extra: Partial<DmsReport> = {},
  status: LinkStatus = 'live',
  answeredChallengeId: number | null = null,
): LinkSnapshot {
  const dms: DmsReport | null = state === null ? null : {
    state, challengeId: null, firstAid: null, lostSensor: null, code: null, answer: true, since: 0, timed: true, ...extra,
  };
  return { status, host: '192.168.1.20', dms, answeredChallengeId, rejectedFrames: 0, lastError: null };
}

/** Feeds snapshots in order and returns the line chosen for each (null: silent). */
function run(snapshots: LinkSnapshot[], start: VoiceMemory = FRESH): (string | null)[] {
  let memory = start;
  return snapshots.map((s) => {
    const result = nextCue(memory, s);
    memory = result.memory;
    return result.cue?.line ?? null;
  });
}

describe('script', () => {
  test('every line the rules can choose exists, with Tunisian text unless medical', () => {
    const chosen = ['L01', 'L04', 'L05', 'L06', 'L07', 'L08', 'L09', 'L10T', 'L11T', 'L12', 'L14',
      'L15', 'L16T'];
    for (const id of chosen) {
      const line = LINES.get(id);
      expect(line).toBeDefined();
      expect(line?.tn).toBeTruthy();
    }
  });

  test('medical lines are drafts: none signed by the medical reviewer yet', () => {
    const medical = [...LINES.values()].filter((l) => l.medical);
    expect(medical.length).toBeGreaterThan(0);
    for (const line of medical) expect(line.reviewedBy).toBeNull();
  });

  test('the spoken code has one ALERT and one VERIFICATION line per digit 2..9', () => {
    for (let d = 2; d <= 9; d += 1) {
      expect(LINES.has(`L10_${d}`)).toBe(true);
      expect(LINES.has(`L11_${d}`)).toBe(true);
    }
  });
});

describe('which line is said', () => {
  test('a normal alert that the driver answers', () => {
    expect(run([
      snap('MONITORING'),
      snap('SUSPECT'),
      snap('ALERT', { challengeId: 4 }),
      snap('MONITORING', {}, 'live', 4),
    ])).toEqual(['L01', null, 'L10T', 'L12']);
  });

  test('an alert that goes all the way to the stop', () => {
    expect(run([
      snap('MONITORING'),
      snap('ALERT', { challengeId: 5 }),
      snap('VERIFICATION', { challengeId: 5 }),
      snap('MRM_REQUESTED'),
      snap('DECELERATING'),
      snap('STOPPED', { firstAid: 'C1_CARDIAC' }),
    ])).toEqual(['L01', 'L10T', 'L11T', 'L14', null, 'L16T']);
  });

  test('alert and stop lines are urgent, so they are spoken even when muted', () => {
    let memory = nextCue(FRESH, snap('MONITORING')).memory;
    for (const s of [snap('ALERT', { challengeId: 1 }), snap('VERIFICATION', { challengeId: 1 }),
      snap('DECELERATING'), snap('STOPPED')]) {
      const result = nextCue(memory, s);
      expect(result.cue?.urgent).toBe(true);
      memory = result.memory;
    }
    expect(nextCue(FRESH, snap('MONITORING')).cue?.urgent).toBe(false);
  });

  test('back to monitoring without an answer says nothing (the laptop decided)', () => {
    expect(run([snap('MONITORING'), snap('ALERT', { challengeId: 6 }), snap('MONITORING')]))
      .toEqual(['L01', 'L10T', null]);
  });

  test('the medical class is never what picks the line', () => {
    const a = run([snap('MONITORING'), snap('STOPPED', { firstAid: 'C1_CARDIAC' })]);
    const b = run([snap('MONITORING'), snap('STOPPED', { firstAid: 'C2_SEIZURE' })]);
    const c = run([snap('MONITORING'), snap('STOPPED', { firstAid: 'C3_UNCERTAIN' })]);
    expect(a).toEqual(b);
    expect(b).toEqual(c);
  });

  test('a sensor lost and recovered', () => {
    expect(run([
      snap('MONITORING'),
      snap('DEGRADED', { lostSensor: 'phone_ppg' }),
      snap('DEGRADED', { lostSensor: 'phone_ppg' }),
      snap('MONITORING'),
    ])).toEqual(['L01', 'L04', null, 'L07']);
  });

  test('the lost sensor picks pulse, camera or the general line', () => {
    expect(lostSensorLine('board_ppg')).toBe('L04');
    expect(lostSensorLine('cardiac')).toBe('L04');
    expect(lostSensorLine('webcam')).toBe('L05');
    expect(lostSensorLine('webcam-posture')).toBe('L05');
    expect(lostSensorLine('can')).toBe('L06');
    expect(lostSensorLine(null)).toBe('L06');
  });

  test('console override is announced', () => {
    expect(run([snap('MONITORING'), snap('DECELERATING'), snap('OVERRIDE')]))
      .toEqual(['L01', 'L14', 'L15']);
  });

  test('a link drop is said once, and its return once', () => {
    expect(run([
      snap('MONITORING'),
      snap('MONITORING', {}, 'lost'),
      snap('MONITORING', {}, 'reconnecting'),
      snap('MONITORING', {}, 'lost'),
      snap('MONITORING'),
      snap('MONITORING'),
    ])).toEqual(['L01', 'L08', null, null, 'L09', null]);
  });

  test('a replayed state after a reconnect is not said again', () => {
    expect(run([
      snap('ALERT', { challengeId: 9 }),
      snap('ALERT', { challengeId: 9 }, 'reconnecting'),
      snap('ALERT', { challengeId: 9 }),
    ])).toEqual(['L10T', 'L08', 'L09']);
  });

  test('a new challenge while still in ALERT is said again', () => {
    expect(run([snap('ALERT', { challengeId: 1 }), snap('ALERT', { challengeId: 2 })]))
      .toEqual(['L10T', 'L10T']);
  });

  test('when the laptop sends a code digit, the alert asks for that digit', () => {
    const start = nextCue(FRESH, snap('MONITORING')).memory;
    expect(nextCue(start, snap('ALERT', { challengeId: 3 }), 7).cue?.line).toBe('L10_7');
    expect(nextCue(start, snap('VERIFICATION', { challengeId: 3 }), 2).cue?.line).toBe('L11_2');
  });

  test('nothing is said before pairing or while waiting for a first report', () => {
    expect(run([snap(null, {}, 'unpaired'), snap(null, {}, 'connecting'), snap(null)]))
      .toEqual([null, null, null]);
  });
});

describe('words on screen', () => {
  const arabic = { L01: 'سالوس يخدم.' };

  test('Tunisian in Latin letters by default, Arabic script when chosen and available', () => {
    expect(lineText('L01', 'tn', 'latin', arabic)).toBe(LINES.get('L01')?.tn);
    expect(lineText('L01', 'tn', 'arabic', arabic)).toBe('سالوس يخدم.');
    expect(lineText('L07', 'tn', 'arabic', arabic)).toBe(LINES.get('L07')?.tn);
  });

  test('English when chosen; English for a medical line with no reviewed Tunisian', () => {
    expect(lineText('L01', 'en', 'latin', arabic)).toBe('SALUS is on. Sensors OK.');
    expect(LINES.get('L21')?.tn).toBeTruthy(); // a draft exists...
    expect(lineText('L21', 'tn', 'latin', arabic)).toBe(LINES.get('L21')?.en); // ...but is not shown
    expect(lineText('L21', 'tn', 'arabic', { L21: 'مسودة' })).toBe(LINES.get('L21')?.en);
  });

  test('an unknown line shows nothing', () => {
    expect(lineText('L999', 'tn', 'latin', arabic)).toBe('');
  });
});
