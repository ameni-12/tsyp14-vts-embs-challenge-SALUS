// Messages of the phone link, as defined by the laptop in src/salus/hmi/server.py and
// schema.py. The laptop sends three frames: {"type":"paired"}, {"type":"hb"} every 0.25 s, and
// {"type":"state", state, challenge_id, first_aid, lost_sensor, code, answer, pad}. `code` is the
// digit the driver may say to answer the current challenge (2 to 9; null outside a challenge).
// `answer` is false once the phone has used its answer budget (the laptop then refuses taps and
// voice; only braking or steering cancels). `pad` is spaces that make every state frame the same
// length, so that its size says nothing about the medical class; it is ignored. Everything that arrives is
// checked here before any other code sees it; only the checked fields are copied out.

export const DMS_STATES = [
  'MONITORING',
  'SUSPECT',
  'ALERT',
  'VERIFICATION',
  'MRM_REQUESTED',
  'DECELERATING',
  'STOPPED',
  'DEGRADED',
  'OVERRIDE',
] as const; // protocol/ids.py SystemState
export type DmsState = (typeof DMS_STATES)[number];

export const FIRST_AID_KINDS = ['C0_NORMAL', 'C1_CARDIAC', 'C2_SEIZURE', 'C3_UNCERTAIN'] as const;
export type FirstAidKind = (typeof FIRST_AID_KINDS)[number]; // protocol/ids.py EventClass

export const MAX_FRAME_CHARS = 2048; // a state frame is about 100 characters
export const MAX_SENSOR_NAME_CHARS = 64;
const MAX_CHALLENGE_ID = 0xffff_ffff;
const PRINTABLE = /^[\x20-\x7e]*$/;

export interface StateMessage {
  type: 'state';
  state: DmsState;
  challengeId: number | null;
  firstAid: FirstAidKind | null;
  lostSensor: string | null;
  code: number | null;
  answer: boolean; // false: the phone may not answer this alert (budget spent)
}
export type ServerMessage = { type: 'paired' } | { type: 'hb' } | StateMessage;

export type ParseResult =
  | { kind: 'ok'; message: ServerMessage }
  | { kind: 'unknown' } // well-formed, but a type this version does not know
  | { kind: 'invalid'; reason: 'not_text' | 'oversize' | 'not_json' | 'schema' };

const invalid = (reason: 'not_text' | 'oversize' | 'not_json' | 'schema'): ParseResult => ({
  kind: 'invalid',
  reason,
});

function parseState(body: Record<string, unknown>): StateMessage | null {
  const state = body.state;
  if (typeof state !== 'string' || !(DMS_STATES as readonly string[]).includes(state)) return null;

  const challenge = body.challenge_id ?? null;
  if (challenge !== null) {
    if (typeof challenge !== 'number' || !Number.isInteger(challenge)) return null;
    if (challenge < 0 || challenge > MAX_CHALLENGE_ID) return null;
  }

  const firstAid = body.first_aid ?? null;
  if (firstAid !== null) {
    if (typeof firstAid !== 'string') return null;
    if (!(FIRST_AID_KINDS as readonly string[]).includes(firstAid)) return null;
  }

  const lostSensor = body.lost_sensor ?? null;
  if (lostSensor !== null) {
    if (typeof lostSensor !== 'string' || lostSensor.length > MAX_SENSOR_NAME_CHARS) return null;
    if (!PRINTABLE.test(lostSensor)) return null;
  }

  const code = body.code ?? null;
  if (code !== null) {
    if (typeof code !== 'number' || !Number.isInteger(code) || code < 2 || code > 9) return null;
  }

  const answer = body.answer ?? true; // absent in frames from older laptops
  if (typeof answer !== 'boolean') return null;
  if (body.answer === null) return null;

  return {
    type: 'state',
    state: state as DmsState,
    answer,
    code: code as number | null,
    challengeId: challenge as number | null,
    firstAid: firstAid as FirstAidKind | null,
    lostSensor: lostSensor as string | null,
  };
}

/** Check one frame from the laptop. Never throws. */
export function parseServerFrame(raw: unknown): ParseResult {
  if (typeof raw !== 'string') return invalid('not_text');
  if (raw.length > MAX_FRAME_CHARS) return invalid('oversize');
  let body: unknown;
  try {
    body = JSON.parse(raw);
  } catch {
    return invalid('not_json');
  }
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return invalid('schema');
  const fields = body as Record<string, unknown>;
  if (typeof fields.type !== 'string') return invalid('schema');

  switch (fields.type) {
    case 'paired':
      return { kind: 'ok', message: { type: 'paired' } };
    case 'hb':
      return { kind: 'ok', message: { type: 'hb' } };
    case 'state': {
      const message = parseState(fields);
      return message ? { kind: 'ok', message } : invalid('schema');
    }
    default:
      return { kind: 'unknown' };
  }
}

// Frames the phone sends. The laptop refuses any extra key (schema.py), so these stay minimal:
// no timestamp, no device name, no health data.

export const helloFrame = (token: string): string => JSON.stringify({ type: 'hello', token });
export const pingFrame = (): string => JSON.stringify({ type: 'ping' });
export const responseFrame = (challengeId: number): string =>
  JSON.stringify({ type: 'response', challenge_id: challengeId });
/** The digit the phone heard the driver say. The laptop checks it against the code it drew. */
export const voiceResponseFrame = (challengeId: number, digit: number): string =>
  JSON.stringify({ type: 'voice_response', challenge_id: challengeId, digit });
