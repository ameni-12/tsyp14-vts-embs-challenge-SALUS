// Hands-free turn taking: decides from the microphone level alone when the driver starts
// talking and when they have finished, like the voice modes of the big assistants. Pure (no
// audio, no clock of its own), so it is tested with made-up levels (tests/voice/turnDetector).
//
// The level is the recorder's metering in dBFS (0 = loudest, about -160 = nothing). The
// threshold follows the car's own noise (engine, road, fan), so a loud cabin is not "speech";
// speech must stand clearly above it for a moment to start a turn, and a pause longer than a
// breath between words ends it. A blip too short to be a sentence (a knock, a cough) is dropped.

export const TURN = {
  pollMs: 100, // how often the caller should push a level
  marginDb: 12, // speech is this much louder than the cabin noise...
  minThresholdDb: -48, // ...but never quieter than this (a silent car)
  maxThresholdDb: -18, // ...and never needs to be louder than this (a noisy one)
  holdDb: 4, // once talking, a slightly quieter syllable still counts as talking
  startMs: 200, // loud this long before a turn starts
  endSilenceMs: 1100, // quiet this long after talking ends the turn
  minSpeechMs: 500, // shorter than this is a knock or a cough: dropped
  maxTurnMs: 15000, // a turn this long is cut and sent
  idleRestartMs: 20000, // with nobody talking, start a fresh recording this often
  floorRise: 0.05, // how fast the noise floor follows the cabin (per push)
} as const;

export type TurnEvent = 'none' | 'speech-start' | 'turn-end' | 'discard' | 'too-long' | 'idle-restart';

export class TurnDetector {
  private floor: number | null = null;
  private talking = false;
  private loudSince: number | null = null;
  private speechStart = 0;
  private lastLoud = 0;
  private recordingStart = 0;

  /** A new recording began at `now`: forget any half-heard turn (the noise floor is kept). */
  reset(now: number): void {
    this.talking = false;
    this.loudSince = null;
    this.recordingStart = now;
  }

  threshold(): number {
    const base = (this.floor ?? -60) + TURN.marginDb;
    return Math.min(TURN.maxThresholdDb, Math.max(TURN.minThresholdDb, base));
  }

  push(db: number | null, now: number): TurnEvent {
    if (this.talking) return this.whileTalking(db, now);
    if (this.floor === null && db !== null) this.floor = db; // the first level sets the cabin noise
    const level = db ?? -160;
    if (level > this.threshold()) {
      this.loudSince ??= now;
      if (now - this.loudSince >= TURN.startMs) {
        this.talking = true;
        this.speechStart = this.loudSince;
        this.lastLoud = now;
        return 'speech-start';
      }
      return 'none';
    }
    this.loudSince = null;
    if (db !== null) this.floor = this.floor === null ? db : this.floor + (db - this.floor) * TURN.floorRise;
    if (now - this.recordingStart >= TURN.idleRestartMs) {
      this.recordingStart = now;
      return 'idle-restart';
    }
    return 'none';
  }

  private whileTalking(db: number | null, now: number): TurnEvent {
    if (db !== null && db > this.threshold() - TURN.holdDb) this.lastLoud = now;
    if (now - this.speechStart >= TURN.maxTurnMs) {
      this.reset(now);
      return 'too-long';
    }
    if (now - this.lastLoud < TURN.endSilenceMs) return 'none';
    const spoke = this.lastLoud - this.speechStart;
    this.reset(now);
    return spoke >= TURN.minSpeechMs ? 'turn-end' : 'discard';
  }
}
