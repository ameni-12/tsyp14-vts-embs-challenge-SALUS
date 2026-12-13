// Which recorded line SALUS says when the driving state changes. Pure: no React, no audio,
// so every rule is tested in tests/voice/lines.test.ts.
//
// This is brick 1 of docs/voice-agent-plan.md: voice OUT only. Nothing here listens, and
// nothing here can send anything to the laptop. Lines that promise something not built yet
// (answering by voice, the automatic call) are replaced by the "interim" lines L10T, L11T, L16T.

import type { LinkSnapshot } from '../link/DmsLink';
import type { DmsState } from '../protocol/messages';
import script from './script.json';

export type VoiceLang = 'tn' | 'en';
export type TunisianScript = 'latin' | 'arabic';

export interface ScriptLine {
  id: string;
  group: string;
  when: string;
  en: string;
  tn: string | null;
  medical: boolean;
  interim: boolean;
  maxSeconds: number | null;
  reviewedBy: string | null;
}

export const LINES: ReadonlyMap<string, ScriptLine> = new Map(
  (script.lines as ScriptLine[]).map((line) => [line.id, line]),
);

/** A line to say. Urgent lines (alert, stop) are said even when the voice is muted. */
export interface Cue {
  line: string;
  urgent: boolean;
}

/** What the voice remembers between two snapshots. */
export interface VoiceMemory {
  greeted: boolean; // the start line (or a first state line) has been said
  linkWasLive: boolean;
  linkLost: boolean; // "link lost" was said and "link restored" not yet
  state: DmsState | null; // the last state a line was chosen for
  challengeId: number | null;
}

export const FRESH: VoiceMemory = {
  greeted: false,
  linkWasLive: false,
  linkLost: false,
  state: null,
  challengeId: null,
};

const STOPPING: ReadonlySet<DmsState> = new Set(['MRM_REQUESTED', 'DECELERATING']);
const ASKING: ReadonlySet<DmsState> = new Set(['ALERT', 'VERIFICATION']);

/** L04 pulse, L05 camera, L06 anything else (source names from the sensor adapters). */
export function lostSensorLine(name: string | null): string {
  const lower = (name ?? '').toLowerCase();
  if (lower.includes('ppg') || lower.includes('pulse') || lower.includes('cardiac')) return 'L04';
  if (lower.includes('webcam') || lower.includes('camera')) return 'L05';
  return 'L06';
}

/**
 * `code` is the digit the laptop asks the driver to say. The laptop does not send it yet
 * (brick 3); until it does, the alert lines ask for a tap.
 */
function stateCue(memory: VoiceMemory, snapshot: LinkSnapshot, code: number | null): Cue | null {
  const dms = snapshot.dms;
  if (dms === null) return null;
  const sameStep = dms.state === memory.state && dms.challengeId === memory.challengeId;
  if (sameStep) return null; // a replayed report after a reconnect is not news
  const before = memory.state;
  switch (dms.state) {
    case 'MONITORING':
      if (!memory.greeted) return { line: 'L01', urgent: false };
      if (before === 'DEGRADED') return { line: 'L07', urgent: false };
      if (before !== null && ASKING.has(before) && memory.challengeId !== null
          && snapshot.answeredChallengeId === memory.challengeId) {
        return { line: 'L12', urgent: false };
      }
      return null;
    case 'DEGRADED':
      return before === 'DEGRADED' ? null : { line: lostSensorLine(dms.lostSensor), urgent: false };
    case 'ALERT':
      return { line: code === null ? 'L10T' : `L10_${code}`, urgent: true };
    case 'VERIFICATION':
      return { line: code === null ? 'L11T' : `L11_${code}`, urgent: true };
    case 'MRM_REQUESTED':
    case 'DECELERATING':
      return before !== null && STOPPING.has(before) ? null : { line: 'L14', urgent: true };
    case 'STOPPED':
      return { line: 'L16T', urgent: true };
    case 'OVERRIDE':
      return { line: 'L15', urgent: false };
    case 'SUSPECT':
      return null; // silent: nothing is certain yet
  }
}

/** The next line to say for this snapshot (at most one), and the updated memory. */
export function nextCue(
  memory: VoiceMemory,
  snapshot: LinkSnapshot,
  code: number | null = null,
): { cue: Cue | null; memory: VoiceMemory } {
  const live = snapshot.status === 'live';
  if (!live) {
    const lostNow = memory.linkWasLive && (snapshot.status === 'lost' || snapshot.status === 'reconnecting');
    return {
      cue: lostNow ? { line: 'L08', urgent: false } : null,
      memory: { ...memory, linkWasLive: false, linkLost: memory.linkLost || lostNow },
    };
  }
  const dms = snapshot.dms;
  const cue = stateCue(memory, snapshot, code);
  const next: VoiceMemory = {
    ...memory,
    linkWasLive: true,
    greeted: memory.greeted || dms !== null,
    state: dms?.state ?? memory.state,
    challengeId: dms?.challengeId ?? null,
  };
  if (cue !== null) return { cue, memory: { ...next, linkLost: false } };
  if (memory.linkLost) return { cue: { line: 'L09', urgent: false }, memory: { ...next, linkLost: false } };
  return { cue: null, memory: next };
}

/** The words to show for a line in the chosen language and script. */
export function lineText(
  id: string,
  lang: VoiceLang,
  tunisianScript: TunisianScript,
  arabic: Readonly<Record<string, string>>,
): string {
  const line = LINES.get(id);
  if (line === undefined) return '';
  // A medical draft is never shown before the medical reviewer signs it: English until then.
  if (lang === 'en' || line.tn === null || (line.medical && line.reviewedBy === null)) return line.en;
  if (tunisianScript === 'arabic' && arabic[id] !== undefined) return arabic[id];
  return line.tn;
}
