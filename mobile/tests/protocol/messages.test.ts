import {
  DMS_STATES,
  MAX_FRAME_CHARS,
  helloFrame,
  parseServerFrame,
  pingFrame,
  responseFrame,
  voiceResponseFrame,
} from '../../src/protocol/messages';

const state = (extra: object = {}) =>
  JSON.stringify({
    type: 'state',
    state: 'MONITORING',
    challenge_id: null,
    first_aid: null,
    lost_sensor: null,
    ...extra,
  });

describe('parseServerFrame: frames the laptop sends', () => {
  test('accepts the pairing confirmation', () => {
    expect(parseServerFrame('{"type":"paired"}')).toEqual({ kind: 'ok', message: { type: 'paired' } });
  });

  test('accepts a heartbeat', () => {
    expect(parseServerFrame('{"type":"hb"}')).toEqual({ kind: 'ok', message: { type: 'hb' } });
  });

  test.each(DMS_STATES)('accepts state %s', (name) => {
    const result = parseServerFrame(state({ state: name }));
    expect(result).toEqual({
      kind: 'ok',
      message: { type: 'state', state: name, challengeId: null, firstAid: null, lostSensor: null, code: null, answer: true },
    });
  });

  test('knows the nine states the DMS can report', () => {
    expect([...DMS_STATES]).toEqual([
      'MONITORING', 'SUSPECT', 'ALERT', 'VERIFICATION', 'MRM_REQUESTED',
      'DECELERATING', 'STOPPED', 'DEGRADED', 'OVERRIDE',
    ]);
  });

  test('carries the challenge id of an alert', () => {
    const result = parseServerFrame(state({ state: 'ALERT', challenge_id: 7 }));
    expect(result).toMatchObject({ kind: 'ok', message: { state: 'ALERT', challengeId: 7 } });
  });

  test('carries the first-aid class once stopped', () => {
    const result = parseServerFrame(state({ state: 'STOPPED', first_aid: 'C2_SEIZURE' }));
    expect(result).toMatchObject({ kind: 'ok', message: { firstAid: 'C2_SEIZURE' } });
  });

  test('says when the phone may no longer answer (the laptop answer budget is spent)', () => {
    const result = parseServerFrame(state({ state: 'ALERT', challenge_id: 3, answer: false }));
    expect(result).toMatchObject({ kind: 'ok', message: { answer: false } });
  });

  test('ignores the padding that keeps every state frame the same length', () => {
    const result = parseServerFrame(state({ state: 'STOPPED', first_aid: 'C1_CARDIAC', pad: '   ' }));
    expect(result.kind).toBe('ok');
  });

  test.each([0, 'no', null])('refuses an answer flag of %p', (answer) => {
    expect(parseServerFrame(state({ state: 'ALERT', challenge_id: 3, answer })).kind).toBe('invalid');
  });

  test('carries the code digit of a challenge', () => {
    const result = parseServerFrame(state({ state: 'ALERT', challenge_id: 3, code: 7 }));
    expect(result).toMatchObject({ kind: 'ok', message: { challengeId: 3, code: 7 } });
  });

  test.each([1, 10, 6.5, '6', true])('refuses a code digit of %p', (code) => {
    expect(parseServerFrame(state({ state: 'ALERT', challenge_id: 3, code })).kind).toBe('invalid');
  });

  test('carries the name of a lost sensor', () => {
    const result = parseServerFrame(state({ state: 'DEGRADED', lost_sensor: 'webcam' }));
    expect(result).toMatchObject({ kind: 'ok', message: { lostSensor: 'webcam' } });
  });

  test('treats absent optional fields as null', () => {
    const result = parseServerFrame('{"type":"state","state":"SUSPECT"}');
    expect(result).toEqual({
      kind: 'ok',
      message: { type: 'state', state: 'SUSPECT', challengeId: null, firstAid: null, lostSensor: null, code: null, answer: true },
    });
  });

  test('ignores keys it does not know and never copies them', () => {
    const result = parseServerFrame(state({ extra: 'x', __proto__x: 1 }));
    expect(result).toEqual({
      kind: 'ok',
      message: { type: 'state', state: 'MONITORING', challengeId: null, firstAid: null, lostSensor: null, code: null, answer: true },
    });
  });
});

describe('parseServerFrame: frames that must be refused', () => {
  test('reports a well-formed frame of an unknown type as unknown, not invalid', () => {
    expect(parseServerFrame('{"type":"vitals","hr":70}')).toEqual({ kind: 'unknown' });
  });

  test.each([
    ['binary data', new ArrayBuffer(4)],
    ['a number', 12],
    ['null', null],
    ['undefined', undefined],
  ])('refuses %s instead of text', (_name, raw) => {
    expect(parseServerFrame(raw).kind).toBe('invalid');
  });

  test.each([
    ['text that is not JSON', 'hello'],
    ['an empty frame', ''],
    ['a JSON array', '[{"type":"hb"}]'],
    ['a JSON string', '"hb"'],
    ['JSON null', 'null'],
    ['an object without a type', '{"state":"ALERT"}'],
    ['a type that is not a string', '{"type":5}'],
  ])('refuses %s', (_name, raw) => {
    expect(parseServerFrame(raw).kind).toBe('invalid');
  });

  test('refuses a frame longer than the limit without parsing it', () => {
    const long = state({ lost_sensor: 'x'.repeat(MAX_FRAME_CHARS) });
    expect(parseServerFrame(long)).toEqual({ kind: 'invalid', reason: 'oversize' });
  });

  test.each([
    ['a state name it does not know', { state: 'SELF_DESTRUCT' }],
    ['a state that is not a string', { state: 2 }],
    ['a lower-case state name', { state: 'alert' }],
    ['a challenge id given as text', { state: 'ALERT', challenge_id: '7' }],
    ['a fractional challenge id', { state: 'ALERT', challenge_id: 1.5 }],
    ['a negative challenge id', { state: 'ALERT', challenge_id: -1 }],
    ['a challenge id above 32 bits', { state: 'ALERT', challenge_id: 2 ** 32 }],
    ['a boolean challenge id', { state: 'ALERT', challenge_id: true }],
    ['a first-aid class it does not know', { state: 'STOPPED', first_aid: 'C9_OTHER' }],
    ['a first-aid class that is not a string', { state: 'STOPPED', first_aid: 1 }],
    ['a lost-sensor name that is not a string', { state: 'DEGRADED', lost_sensor: { a: 1 } }],
    ['a lost-sensor name that is too long', { state: 'DEGRADED', lost_sensor: 'x'.repeat(65) }],
    ['a lost-sensor name with control characters', { state: 'DEGRADED', lost_sensor: 'web\ncam' }],
  ])('refuses a state frame with %s', (_name, extra) => {
    expect(parseServerFrame(state(extra))).toEqual({ kind: 'invalid', reason: 'schema' });
  });
});

describe('frames the phone sends', () => {
  test('hello carries the pairing token and nothing else', () => {
    expect(JSON.parse(helloFrame('t'.repeat(22)))).toEqual({ type: 'hello', token: 't'.repeat(22) });
  });

  test('ping has only a type', () => {
    expect(JSON.parse(pingFrame())).toEqual({ type: 'ping' });
  });

  test('response names the challenge it answers and carries no timestamp', () => {
    expect(JSON.parse(responseFrame(42))).toEqual({ type: 'response', challenge_id: 42 });
  });

  test('voice_response names the challenge and the digit heard, nothing else', () => {
    expect(JSON.parse(voiceResponseFrame(42, 6))).toEqual({ type: 'voice_response', challenge_id: 42, digit: 6 });
  });
});
