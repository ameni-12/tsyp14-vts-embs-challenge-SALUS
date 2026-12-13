// The phone's end of the link to the driver monitoring system (DMS) on the laptop.
// Plain TypeScript: no React, no storage. The socket and the clock are passed in so the whole
// behaviour is unit-tested (tests/protocol/link.test.ts).
//
// What it may do: pair with the token, mirror what the DMS reports, and send "I'm OK" for the
// current challenge. It has no message that triggers, approves or cancels a stop.
//
// Nothing here is written to disk. The token, the address and the last state live in memory
// and are gone when the app closes.

import {
  type DmsState,
  type FirstAidKind,
  helloFrame,
  parseServerFrame,
  pingFrame,
  responseFrame,
  type StateMessage,
  voiceResponseFrame,
} from '../protocol/messages';
import type { Pairing } from '../protocol/pairing';

const VOICE_TRIES = 2; // the laptop examines at most two spoken answers per challenge

export const PING_MS = 500; // the laptop drops a phone that is silent for 5 s
export const LOST_MS = 1000; // the laptop heartbeats every 250 ms; 1 s of silence is a lost link
export const WATCHDOG_MS = 200;
export const DEAD_MS = 3000; // a socket silent this long is replaced
export const PAIR_TIMEOUT_MS = 3000; // the laptop answers a hello at once
export const RETRY_MIN_MS = 1000;
export const RETRY_MAX_MS = 5000;

const CLOSE_REFUSED = 1008; // bad token, bad origin: server.py CLOSE_POLICY
const CLOSE_BUSY = 4409; // another phone is paired: server.py CLOSE_BUSY
const CLOSE_BY_APP = 4000;
const MAX_ERROR_CHARS = 200;

export interface SocketLike {
  send(data: string): void;
  close(code?: number): void;
  onopen: (() => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onclose: ((event: { code?: number }) => void) | null;
  onerror: ((event: { message?: string }) => void) | null;
}
export type SocketFactory = (url: string, origin: string) => SocketLike;

export type LinkStatus =
  | 'unpaired'
  | 'connecting'
  | 'live' // paired and heard from within the last second
  | 'lost' // paired, but silent for more than a second
  | 'reconnecting'
  | 'busy' // another phone holds the link
  | 'refused'; // the laptop refused the token: pair again

export interface DmsReport {
  state: DmsState;
  challengeId: number | null;
  firstAid: FirstAidKind | null;
  lostSensor: string | null;
  code: number | null; // the digit to say for this challenge, if the laptop drew one
  answer: boolean; // false once the laptop refuses answers from the phone (budget spent)
  since: number; // clock value when this state was received
  timed: boolean; // true only if the state was seen to begin (not replayed, not after a gap)
}

export interface LinkSnapshot {
  status: LinkStatus;
  host: string | null;
  dms: DmsReport | null; // the last report; it is current only while status is "live"
  answeredChallengeId: number | null;
  rejectedFrames: number;
  lastError: string | null;
}

export interface DmsLinkOptions {
  createSocket: SocketFactory;
  now?: () => number; // monotonic milliseconds
}

type Timer = ReturnType<typeof setTimeout>;

export class DmsLink {
  private readonly createSocket: SocketFactory;
  /** The clock every time in a snapshot is measured on. Screens use it for the countdown. */
  readonly now: () => number;
  private readonly listeners = new Set<() => void>();
  private snapshot: LinkSnapshot = {
    status: 'unpaired',
    host: null,
    dms: null,
    answeredChallengeId: null,
    rejectedFrames: 0,
    lastError: null,
  };

  private pairing: Pairing | null = null;
  private socket: SocketLike | null = null;
  private paired = false;
  private lastHeard = 0;
  private stateSeenOnSocket = false;
  private retryMs = RETRY_MIN_MS;
  private retryTimer: Timer | null = null;
  private pairTimer: Timer | null = null;
  private pingTimer: Timer | null = null;
  private watchdogTimer: Timer | null = null;
  private voiceTries: { challengeId: number | null; count: number } = { challengeId: null, count: 0 };

  constructor(options: DmsLinkOptions) {
    this.createSocket = options.createSocket;
    this.now = options.now ?? (() => performance.now());
  }

  getSnapshot = (): LinkSnapshot => this.snapshot;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  /** Start (or restart) the link with a pairing read from the laptop's QR code. */
  pair(pairing: Pairing): void {
    this.teardown();
    this.pairing = pairing;
    this.retryMs = RETRY_MIN_MS;
    this.update({
      status: 'connecting',
      host: pairing.host,
      dms: null,
      answeredChallengeId: null,
      lastError: null,
    });
    this.open();
  }

  /**
   * Where the spoken assistant listens: the laptop's next port, with the same pairing token
   * (salus/assistant). Null when not paired. The token stays in memory, as everywhere else.
   */
  assistantEndpoint(): { url: string; token: string } | null {
    const pairing = this.pairing;
    if (pairing === null) return null;
    const host = pairing.host.includes(':') ? `[${pairing.host}]` : pairing.host;
    return { url: `https://${host}:${pairing.port + 1}`, token: pairing.token };
  }

  /** Close the link and forget the token and everything received. */
  unpair(): void {
    this.teardown();
    this.pairing = null;
    this.update({ status: 'unpaired', host: null, dms: null, answeredChallengeId: null, lastError: null });
  }

  /**
   * "I'm OK": tells the DMS the driver responded to the current challenge. Sent at most once
   * per challenge, only while the link is live and the DMS is asking. Returns whether it was sent.
   */
  respond(): boolean {
    const { status, dms, answeredChallengeId } = this.snapshot;
    if (status !== 'live' || dms === null || dms.challengeId === null) return false;
    if (dms.state !== 'ALERT' && dms.state !== 'VERIFICATION') return false;
    if (answeredChallengeId === dms.challengeId) return false;
    if (!this.send(responseFrame(dms.challengeId))) return false;
    this.update({ answeredChallengeId: dms.challengeId });
    return true;
  }

  /**
   * The driver said a digit for the current challenge. Sent at most twice per challenge (the
   * laptop examines no more); whether it was the right digit only the laptop knows, and the
   * answer shows as the state going back to MONITORING. Returns whether it was sent.
   */
  respondByVoice(digit: number): boolean {
    const { status, dms, answeredChallengeId } = this.snapshot;
    if (status !== 'live' || dms === null || dms.challengeId === null || dms.code === null) return false;
    if (dms.state !== 'ALERT' && dms.state !== 'VERIFICATION') return false;
    if (answeredChallengeId === dms.challengeId) return false;
    if (!Number.isInteger(digit) || digit < 2 || digit > 9) return false;
    if (this.voiceTries.challengeId !== dms.challengeId) this.voiceTries = { challengeId: dms.challengeId, count: 0 };
    if (this.voiceTries.count >= VOICE_TRIES) return false;
    if (!this.send(voiceResponseFrame(dms.challengeId, digit))) return false;
    this.voiceTries.count += 1;
    return true;
  }

  // -------------------------------------------------------------------------------------------

  private open(): void {
    const pairing = this.pairing;
    if (pairing === null) return;
    let socket: SocketLike;
    try {
      socket = this.createSocket(pairing.wsUrl, pairing.origin);
    } catch (error) {
      this.update({ lastError: describe(error) });
      this.retryLater('reconnecting');
      return;
    }
    this.socket = socket;
    this.paired = false;
    this.stateSeenOnSocket = false;
    // Each handler first checks that its socket is still the current one: a replaced socket
    // can no longer change anything.
    socket.onopen = () => {
      if (this.socket === socket) this.send(helloFrame(pairing.token));
    };
    socket.onmessage = (event) => {
      if (this.socket === socket) this.receive(event.data);
    };
    socket.onerror = (event) => {
      if (this.socket === socket) this.update({ lastError: describe(event?.message) });
    };
    socket.onclose = (event) => {
      if (this.socket === socket) this.closed(event?.code);
    };
    this.pairTimer = setTimeout(() => this.dropAndRetry(), PAIR_TIMEOUT_MS);
  }

  private receive(data: unknown): void {
    const heardBefore = this.lastHeard;
    const now = this.now();
    const result = parseServerFrame(data);
    if (result.kind === 'unknown') {
      this.update({ rejectedFrames: this.snapshot.rejectedFrames + 1 });
      return;
    }
    if (result.kind === 'invalid') return this.reject();
    const message = result.message;

    if (!this.paired) {
      if (message.type !== 'paired') return this.reject();
      this.paired = true;
      this.lastHeard = now;
      this.retryMs = RETRY_MIN_MS;
      this.clearTimer('pairTimer');
      this.pingTimer = setInterval(() => this.send(pingFrame()), PING_MS);
      this.watchdogTimer = setInterval(() => this.watch(), WATCHDOG_MS);
      // The laptop replays its current state right after this frame; until it does, nothing
      // from the previous connection is shown. An answer sent on the old socket may not have
      // arrived, so the driver may answer again; the laptop counts one answer per challenge.
      this.update({ status: 'live', dms: null, answeredChallengeId: null, lastError: null });
      return;
    }

    this.lastHeard = now;
    if (message.type === 'state') this.report(message, now, now - heardBefore > LOST_MS);
    if (this.snapshot.status !== 'live') this.update({ status: 'live' });
  }

  private report(message: StateMessage, now: number, afterGap: boolean): void {
    const previous = this.snapshot.dms;
    const first = !this.stateSeenOnSocket;
    this.stateSeenOnSocket = true;
    const same =
      previous !== null &&
      previous.state === message.state &&
      previous.challengeId === message.challengeId;
    this.update({
      dms: {
        state: message.state,
        challengeId: message.challengeId,
        firstAid: message.firstAid,
        lostSensor: message.lostSensor,
        code: message.code,
        answer: message.answer,
        since: same ? previous.since : now,
        timed: same ? previous.timed : !first && !afterGap,
      },
    });
  }

  /** A frame that fails validation: the state can no longer be vouched for, so start again. */
  private reject(): void {
    this.update({ rejectedFrames: this.snapshot.rejectedFrames + 1 });
    this.dropAndRetry();
  }

  private watch(): void {
    const silent = this.now() - this.lastHeard;
    if (silent > DEAD_MS) this.dropAndRetry();
    else if (silent > LOST_MS && this.snapshot.status === 'live') this.update({ status: 'lost' });
  }

  private closed(code: number | undefined): void {
    this.teardown();
    if (code === CLOSE_REFUSED) {
      this.pairing = null; // the token is wrong or out of date: forget it
      this.update({ status: 'refused', host: null });
      return;
    }
    this.retryLater(code === CLOSE_BUSY ? 'busy' : 'reconnecting');
  }

  private dropAndRetry(): void {
    this.teardown();
    this.retryLater('reconnecting');
  }

  private retryLater(status: 'busy' | 'reconnecting'): void {
    this.update({ status });
    this.retryTimer = setTimeout(() => this.open(), this.retryMs);
    this.retryMs = Math.min(this.retryMs * 2, RETRY_MAX_MS);
  }

  private send(frame: string): boolean {
    if (this.socket === null) return false;
    try {
      this.socket.send(frame);
      return true;
    } catch {
      return false;
    }
  }

  private teardown(): void {
    this.clearTimer('retryTimer');
    this.clearTimer('pairTimer');
    this.clearTimer('pingTimer');
    this.clearTimer('watchdogTimer');
    const socket = this.socket;
    this.socket = null;
    this.paired = false;
    if (socket !== null) {
      try {
        socket.close(CLOSE_BY_APP);
      } catch {
        // already closed
      }
    }
  }

  private clearTimer(name: 'retryTimer' | 'pairTimer' | 'pingTimer' | 'watchdogTimer'): void {
    const timer = this[name];
    if (timer !== null) clearTimeout(timer); // clearTimeout also clears intervals
    this[name] = null;
  }

  private update(changes: Partial<LinkSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...changes };
    for (const listener of [...this.listeners]) listener();
  }
}

function describe(error: unknown): string {
  const text = error instanceof Error ? error.message : typeof error === 'string' ? error : 'socket error';
  return text.slice(0, MAX_ERROR_CHARS);
}
