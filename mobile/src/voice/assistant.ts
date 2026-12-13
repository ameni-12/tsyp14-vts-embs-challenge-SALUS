// Talks to the laptop's spoken assistant (salus/assistant/server.py). The phone only records
// and plays: the keys, the model and the safety checks are all on the laptop, which refuses
// every turn outside normal driving. This file is pure apart from `fetch`, so it is tested
// with a fake (tests/voice/assistant.test.ts).

import type { DmsState } from '../protocol/messages';
import type { VoiceLang } from './lines';

/** The assistant is offered only while driving is normal; the laptop checks this again. */
export const TALK_STATES: ReadonlySet<DmsState> = new Set(['MONITORING', 'DEGRADED']);
export const MAX_RECORDING_MS = 8000;
const MAX_SAY_CHARS = 400;
const AUDIO_PATH = /^\/assistant\/audio\/[A-Za-z0-9_-]{16,64}$/;
const LINE_ID = /^L\d{2}[A-Za-z0-9_]*$/;

export type AssistantAnswer =
  | { kind: 'say'; heard: string; say: string; audioUrl: string | null } // null: text only
  | { kind: 'line'; heard: string; line: string }
  | { kind: 'closed' } // an alert began, or not normal driving: say nothing
  | { kind: 'busy' }
  | { kind: 'unavailable' } // no internet, a service failed, or a malformed answer
  | { kind: 'refused' }; // token refused: pair again

export interface Endpoint {
  url: string;
  token: string;
}

export type FetchLike = (url: string, init: {
  method: string;
  headers: Record<string, string>;
  body?: unknown;
  signal?: AbortSignal;
}) => Promise<{ status: number; json(): Promise<unknown>; blob(): Promise<unknown> }>;

const str = (value: unknown, max: number): string | null =>
  typeof value === 'string' && value.length <= max ? value : null;

/** Checks the laptop's answer field by field; anything unexpected counts as unavailable. */
export function parseAnswer(status: number, body: unknown, base: string): AssistantAnswer {
  if (status === 409) return { kind: 'closed' };
  if (status === 429) return { kind: 'busy' };
  if (status === 401 || status === 403) return { kind: 'refused' };
  if (status !== 200 || typeof body !== 'object' || body === null) return { kind: 'unavailable' };
  const b = body as Record<string, unknown>;
  const heard = str(b.heard, 400) ?? '';
  if (b.kind === 'line') {
    const line = str(b.line, 16);
    return line !== null && LINE_ID.test(line) ? { kind: 'line', heard, line } : { kind: 'unavailable' };
  }
  if (b.kind === 'say') {
    const say = str(b.say, MAX_SAY_CHARS);
    if (say === null) return { kind: 'unavailable' };
    if (b.audio === null) return { kind: 'say', heard, say, audioUrl: null }; // the voice failed
    const audio = str(b.audio, 100);
    if (audio === null || !AUDIO_PATH.test(audio)) return { kind: 'unavailable' };
    return { kind: 'say', heard, say, audioUrl: `${base}${audio}` };
  }
  return { kind: 'unavailable' };
}

/** Words shown on screen: the voice tags are for the voice only. */
export function shownText(say: string): string {
  return say.replace(/\[[^\][]{0,24}\]/g, ' ').replace(/\s+/g, ' ').trim();
}

/** Sends one recording and returns what to do with the answer. Never throws. */
export async function sendTurn(
  endpoint: Endpoint,
  recordingUri: string,
  lang: VoiceLang,
  fetchImpl: FetchLike,
  signal?: AbortSignal,
): Promise<AssistantAnswer> {
  try {
    const audio = await (await fetchImpl(recordingUri, { method: 'GET', headers: {} })).blob();
    const response = await fetchImpl(`${endpoint.url}/assistant/turn`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${endpoint.token}`,
        'Content-Type': 'audio/mp4',
        'X-Salus-Lang': lang,
      },
      body: audio,
      signal,
    });
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    return parseAnswer(response.status, body, endpoint.url);
  } catch {
    return signal?.aborted ? { kind: 'closed' } : { kind: 'unavailable' };
  }
}

/** Headers for fetching the reply audio (the same token). */
export const audioHeaders = (endpoint: Endpoint): Record<string, string> => ({
  Authorization: `Bearer ${endpoint.token}`,
});

export type AssistantStatus = 'open' | 'closed' | 'missing' | 'refused';

/**
 * Is the laptop's assistant running? 'missing' when nothing answers on its port (it starts only
 * when the laptop has its keys), so the phone says so instead of listening for nothing.
 */
export async function checkAssistant(endpoint: Endpoint, fetchImpl: FetchLike): Promise<AssistantStatus> {
  try {
    const response = await fetchImpl(`${endpoint.url}/assistant/status`, {
      method: 'GET',
      headers: audioHeaders(endpoint),
    });
    if (response.status === 401 || response.status === 403) return 'refused';
    if (response.status !== 200) return 'missing';
    const body = (await response.json()) as { open?: unknown } | null;
    if (body === null || typeof body.open !== 'boolean') return 'missing';
    return body.open ? 'open' : 'closed';
  } catch {
    return 'missing';
  }
}
