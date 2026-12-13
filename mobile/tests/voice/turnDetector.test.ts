import { TurnDetector, TURN } from '../../src/voice/turnDetector';

const QUIET = -55;
const VOICE = -22;

/** Feeds `db` every 100 ms for `ms`, returning the events that were not 'none'. */
function feed(d: TurnDetector, clock: { t: number }, db: number, ms: number): string[] {
  const events: string[] = [];
  for (let i = 0; i < ms; i += 100) {
    clock.t += 100;
    const event = d.push(db, clock.t);
    if (event !== 'none') events.push(event);
  }
  return events;
}

function fresh() {
  const clock = { t: 0 };
  const d = new TurnDetector();
  d.reset(clock.t);
  return { d, clock };
}

test('silence alone never starts a turn', () => {
  const { d, clock } = fresh();
  expect(feed(d, clock, QUIET, 5000)).toEqual([]);
});

test('a spoken sentence starts a turn and ends it after the driver stops talking', () => {
  const { d, clock } = fresh();
  feed(d, clock, QUIET, 1000);
  expect(feed(d, clock, VOICE, 1500)).toEqual(['speech-start']);
  const after = feed(d, clock, QUIET, TURN.endSilenceMs + 200);
  expect(after).toEqual(['turn-end']);
});

test('short pauses between words do not end the turn', () => {
  const { d, clock } = fresh();
  feed(d, clock, QUIET, 1000);
  feed(d, clock, VOICE, 800);
  expect(feed(d, clock, QUIET, 500)).toEqual([]);
  expect(feed(d, clock, VOICE, 800)).toEqual([]);
  expect(feed(d, clock, QUIET, TURN.endSilenceMs + 200)).toEqual(['turn-end']);
});

test('a short knock or cough is dropped, not sent', () => {
  const { d, clock } = fresh();
  feed(d, clock, QUIET, 1000);
  const events = [...feed(d, clock, VOICE, 300), ...feed(d, clock, QUIET, TURN.endSilenceMs + 200)];
  expect(events).toEqual(['speech-start', 'discard']);
});

test('the threshold follows the noise of the car: a loud cabin is not speech', () => {
  const { d, clock } = fresh();
  expect(feed(d, clock, -35, 6000)).toEqual([]); // steady road noise
  expect(feed(d, clock, -14, 1200)).toEqual(['speech-start']); // clearly above it
});

test('a very long turn is cut and sent', () => {
  const { d, clock } = fresh();
  feed(d, clock, QUIET, 500);
  const events = feed(d, clock, VOICE, TURN.maxTurnMs + 500);
  expect(events.slice(0, 2)).toEqual(['speech-start', 'too-long']); // the caller then sends it
});

test('a long silence asks for a fresh recording so files stay small', () => {
  const { d, clock } = fresh();
  expect(feed(d, clock, QUIET, TURN.idleRestartMs + 100)).toEqual(['idle-restart']);
});

test('no level (metering unavailable) counts as silence', () => {
  const { d, clock } = fresh();
  clock.t += 100;
  expect(d.push(null, clock.t)).toBe('none');
});
