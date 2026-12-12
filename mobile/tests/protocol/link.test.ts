import { DmsLink, LOST_MS, PING_MS } from '../../src/link/DmsLink';
import { DMS_STATES } from '../../src/protocol/messages';
import type { Pairing } from '../../src/protocol/pairing';
import { FakeSocket, stateFrame } from './fakeSocket';

const TOKEN = 'AbCdEfGhIjKlMnOpQrStUv';
const PAIRING: Pairing = {
  host: '192.168.1.20',
  port: 8444,
  token: TOKEN,
  wsUrl: 'wss://192.168.1.20:8444/ws',
  origin: 'https://192.168.1.20:8444',
};

let sockets: FakeSocket[];
let link: DmsLink;
const last = () => sockets[sockets.length - 1];
const status = () => link.getSnapshot().status;

/** Laptop heartbeats every 0.25 s for `ms`, as hmi/server.py does. */
function heartbeatFor(ms: number, socket = last()): void {
  for (let elapsed = 0; elapsed < ms; elapsed += 250) {
    jest.advanceTimersByTime(250);
    socket.receive({ type: 'hb' });
  }
}

function pairAndConnect(): FakeSocket {
  link.pair(PAIRING);
  const socket = last();
  socket.open();
  socket.receive({ type: 'paired' });
  return socket;
}

beforeEach(() => {
  jest.useFakeTimers();
  sockets = [];
  link = new DmsLink({
    createSocket: (url, origin) => {
      const socket = new FakeSocket(url, origin);
      sockets.push(socket);
      return socket;
    },
    now: () => jest.now(),
  });
});

afterEach(() => {
  link.unpair();
  jest.useRealTimers();
});

describe('connecting and pairing', () => {
  test('starts unpaired and opens no socket', () => {
    expect(status()).toBe('unpaired');
    expect(sockets).toHaveLength(0);
  });

  test('opens a TLS socket to the laptop with the laptop as Origin', () => {
    link.pair(PAIRING);
    expect(last().url).toBe('wss://192.168.1.20:8444/ws');
    expect(last().origin).toBe('https://192.168.1.20:8444');
    expect(status()).toBe('connecting');
  });

  test('sends the token as the first and only frame once the socket opens', () => {
    link.pair(PAIRING);
    last().open();
    expect(last().sentFrames).toEqual([{ type: 'hello', token: TOKEN }]);
    expect(status()).toBe('connecting');
  });

  test('is live once the laptop confirms the pairing', () => {
    pairAndConnect();
    expect(status()).toBe('live');
    expect(link.getSnapshot().host).toBe('192.168.1.20');
  });

  test('pings twice a second so the laptop knows the phone is there', () => {
    const socket = pairAndConnect();
    heartbeatFor(2 * PING_MS);
    expect(socket.sentFrames.filter((f) => (f as { type: string }).type === 'ping')).toHaveLength(2);
  });

  test('tells subscribers about every change and stops after unsubscribe', () => {
    const seen: string[] = [];
    const unsubscribe = link.subscribe(() => seen.push(status()));
    pairAndConnect();
    unsubscribe();
    last().drop();
    expect(seen).toEqual(['connecting', 'live']);
  });

  test('keeps the same snapshot object while nothing changes', () => {
    pairAndConnect();
    const before = link.getSnapshot();
    last().receive({ type: 'hb' });
    expect(link.getSnapshot()).toBe(before);
  });
});

describe('pairing failures', () => {
  test('a refused token ends the pairing and is not retried', () => {
    link.pair(PAIRING);
    last().open();
    last().drop(1008);
    expect(status()).toBe('refused');
    jest.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(1);
  });

  test('after a refusal the address is cleared and no answer can be sent', () => {
    link.pair(PAIRING);
    last().open();
    last().drop(1008);
    expect(link.getSnapshot().host).toBeNull();
    expect(link.respond()).toBe(false);
  });

  test('when another phone holds the link it says so and keeps trying', () => {
    link.pair(PAIRING);
    last().open();
    last().drop(4409);
    expect(status()).toBe('busy');
    jest.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
  });

  test('gives up on a socket that is not confirmed within 3 s and tries again', () => {
    link.pair(PAIRING);
    last().open();
    jest.advanceTimersByTime(3000);
    expect(sockets[0].closedWith).not.toBeNull();
    expect(status()).toBe('reconnecting');
    jest.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
  });

  test('keeps the reason when the socket fails, for example on an untrusted certificate', () => {
    link.pair(PAIRING);
    last().fail('java.security.cert.CertPathValidatorException: Trust anchor not found');
    last().drop(1006);
    expect(status()).toBe('reconnecting');
    expect(link.getSnapshot().lastError).toContain('Trust anchor');
  });

  test('waits longer between attempts, up to 5 s', () => {
    link.pair(PAIRING);
    const gaps: number[] = [];
    for (let attempt = 0; attempt < 5; attempt++) {
      const count = sockets.length;
      last().drop(1006);
      let waited = 0;
      while (sockets.length === count) {
        jest.advanceTimersByTime(500);
        waited += 500;
      }
      gaps.push(waited);
    }
    expect(gaps).toEqual([1000, 2000, 4000, 5000, 5000]);
  });
});

describe('what the DMS reports', () => {
  test('has no DMS state before the laptop sends one', () => {
    pairAndConnect();
    expect(link.getSnapshot().dms).toBeNull();
  });

  test.each(DMS_STATES)('mirrors state %s', (name) => {
    const socket = pairAndConnect();
    socket.receive(stateFrame(name));
    expect(link.getSnapshot().dms).toMatchObject({ state: name });
  });

  test('keeps the challenge id, first-aid class and lost sensor of the latest frame', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT', { challenge_id: 3 }));
    expect(link.getSnapshot().dms).toMatchObject({ state: 'ALERT', challengeId: 3 });
    socket.receive(stateFrame('STOPPED', { first_aid: 'C1_CARDIAC' }));
    expect(link.getSnapshot().dms).toMatchObject({ state: 'STOPPED', challengeId: null, firstAid: 'C1_CARDIAC' });
    socket.receive(stateFrame('DEGRADED', { lost_sensor: 'webcam' }));
    expect(link.getSnapshot().dms).toMatchObject({ state: 'DEGRADED', lostSensor: 'webcam' });
  });

  test('times a state from the moment it was seen to begin', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    heartbeatFor(1000);
    socket.receive(stateFrame('ALERT', { challenge_id: 1 }));
    expect(link.getSnapshot().dms).toMatchObject({ since: jest.now(), timed: true });
  });

  test('does not restart the timing when the laptop repeats the same state', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    socket.receive(stateFrame('ALERT', { challenge_id: 1 }));
    const began = jest.now();
    heartbeatFor(500);
    socket.receive(stateFrame('ALERT', { challenge_id: 1 }));
    expect(link.getSnapshot().dms).toMatchObject({ since: began, timed: true });
  });

  test('marks the first state after connecting as untimed: it may have begun earlier', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('VERIFICATION', { challenge_id: 1 }));
    expect(link.getSnapshot().dms).toMatchObject({ state: 'VERIFICATION', timed: false });
  });
});

describe('malformed messages', () => {
  test('a frame that is not valid drops the connection and is counted', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    socket.receive('{"type":"state","state":"SELF_DESTRUCT"}');
    expect(socket.closedWith).not.toBeNull();
    expect(status()).toBe('reconnecting');
    expect(link.getSnapshot().rejectedFrames).toBe(1);
  });

  test('a malformed frame never changes the reported state', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    socket.receive('not json');
    expect(link.getSnapshot().dms).toMatchObject({ state: 'MONITORING' });
  });

  test('binary data is refused', () => {
    const socket = pairAndConnect();
    socket.receiveRaw(new ArrayBuffer(8));
    expect(status()).toBe('reconnecting');
  });

  test('reconnects after a malformed frame so the laptop can state the truth again', () => {
    const socket = pairAndConnect();
    socket.receive('[]');
    jest.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
    expect(socket.sent.filter((t) => t.includes('ping'))).toHaveLength(0);
  });

  test('a well-formed frame of an unknown type is counted and ignored', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    socket.receive({ type: 'vitals', hr: 70 });
    expect(status()).toBe('live');
    expect(link.getSnapshot().rejectedFrames).toBe(1);
    expect(link.getSnapshot().dms).toMatchObject({ state: 'MONITORING' });
  });

  test('a state frame before the pairing is confirmed is refused', () => {
    link.pair(PAIRING);
    last().open();
    last().receive(stateFrame('STOPPED', { first_aid: 'C1_CARDIAC' }));
    expect(link.getSnapshot().dms).toBeNull();
    expect(status()).toBe('reconnecting');
  });

  test('frames from a socket that was already replaced are ignored', () => {
    const old = pairAndConnect();
    old.receive(stateFrame('MONITORING'));
    old.drop(1006);
    jest.advanceTimersByTime(1000);
    last().open();
    last().receive({ type: 'paired' });
    old.receive(stateFrame('STOPPED'));
    expect(link.getSnapshot().dms).toBeNull();
  });
});

describe('lost link', () => {
  test('stays live while heartbeats arrive', () => {
    pairAndConnect();
    heartbeatFor(10_000);
    expect(status()).toBe('live');
  });

  test('reports the link lost within 1.2 s of the last frame', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    jest.advanceTimersByTime(LOST_MS);
    expect(status()).toBe('live');
    jest.advanceTimersByTime(200);
    expect(status()).toBe('lost');
  });

  test('keeps the last state for display but no longer live', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('STOPPED', { first_aid: 'C2_SEIZURE' }));
    jest.advanceTimersByTime(1500);
    expect(status()).not.toBe('live');
    expect(link.getSnapshot().dms).toMatchObject({ state: 'STOPPED', firstAid: 'C2_SEIZURE' });
  });

  test('is live again as soon as a frame arrives', () => {
    const socket = pairAndConnect();
    jest.advanceTimersByTime(1500);
    socket.receive({ type: 'hb' });
    expect(status()).toBe('live');
  });

  test('a state that arrives after a silent gap is untimed', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    jest.advanceTimersByTime(1500);
    socket.receive(stateFrame('ALERT', { challenge_id: 2 }));
    expect(link.getSnapshot().dms).toMatchObject({ state: 'ALERT', timed: false });
  });

  test('replaces a socket that has been silent for 3 s', () => {
    const socket = pairAndConnect();
    jest.advanceTimersByTime(3200);
    expect(socket.closedWith).not.toBeNull();
    expect(status()).toBe('reconnecting');
    jest.advanceTimersByTime(1000);
    expect(sockets).toHaveLength(2);
  });

  test('is not live the moment the socket closes', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    socket.drop(1006);
    expect(status()).toBe('reconnecting');
  });

  test('forgets the old state when a new connection is confirmed', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT', { challenge_id: 1 }));
    socket.drop(1006);
    jest.advanceTimersByTime(1000);
    last().open();
    last().receive({ type: 'paired' });
    expect(status()).toBe('live');
    expect(link.getSnapshot().dms).toBeNull();
  });

  test('stops pinging a socket that has closed', () => {
    const socket = pairAndConnect();
    socket.drop(1006);
    jest.advanceTimersByTime(900);
    expect(socket.sent.filter((t) => t.includes('ping'))).toHaveLength(0);
  });
});

describe('"I\'m OK" response', () => {
  test('answers the current challenge by its id', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT', { challenge_id: 7 }));
    expect(link.respond()).toBe(true);
    expect(socket.sentFrames).toContainEqual({ type: 'response', challenge_id: 7 });
    expect(link.getSnapshot().answeredChallengeId).toBe(7);
  });

  test('answers during verification too', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('VERIFICATION', { challenge_id: 8 }));
    expect(link.respond()).toBe(true);
  });

  test('sends one answer per challenge', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT', { challenge_id: 7 }));
    link.respond();
    expect(link.respond()).toBe(false);
    expect(socket.sent.filter((t) => t.includes('response'))).toHaveLength(1);
  });

  test('can answer a new challenge after answering an older one', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT', { challenge_id: 7 }));
    link.respond();
    socket.receive(stateFrame('MONITORING'));
    socket.receive(stateFrame('ALERT', { challenge_id: 8 }));
    expect(link.respond()).toBe(true);
  });

  test.each(['MONITORING', 'SUSPECT', 'MRM_REQUESTED', 'DECELERATING', 'STOPPED', 'DEGRADED', 'OVERRIDE'])(
    'sends nothing in state %s: the phone cannot cancel a stop',
    (name) => {
      const socket = pairAndConnect();
      socket.receive(stateFrame(name, { challenge_id: 7 }));
      expect(link.respond()).toBe(false);
      expect(socket.sent.filter((t) => t.includes('response'))).toHaveLength(0);
    },
  );

  test('can answer again after a reconnect: the first answer may not have arrived', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT', { challenge_id: 7 }));
    link.respond();
    socket.drop(1006);
    jest.advanceTimersByTime(1000);
    last().open();
    last().receive({ type: 'paired' });
    last().receive(stateFrame('VERIFICATION', { challenge_id: 7 }));
    expect(link.respond()).toBe(true);
    expect(last().sentFrames).toContainEqual({ type: 'response', challenge_id: 7 });
  });

  test('sends nothing when the alert has no challenge id', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT'));
    expect(link.respond()).toBe(false);
  });

  test('sends nothing while the link is lost, and says so', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT', { challenge_id: 7 }));
    jest.advanceTimersByTime(1500);
    expect(link.respond()).toBe(false);
    expect(link.getSnapshot().answeredChallengeId).toBeNull();
  });

  test('does not mark the challenge answered if the socket refuses the frame', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('ALERT', { challenge_id: 7 }));
    socket.send = () => {
      throw new Error('not open');
    };
    expect(link.respond()).toBe(false);
    expect(link.getSnapshot().answeredChallengeId).toBeNull();
  });
});

describe('unpairing', () => {
  test('closes the socket, forgets the token and the state, and does not reconnect', () => {
    const socket = pairAndConnect();
    socket.receive(stateFrame('MONITORING'));
    link.unpair();
    expect(socket.closedWith).not.toBeNull();
    expect(link.getSnapshot()).toMatchObject({ status: 'unpaired', host: null, dms: null });
    jest.advanceTimersByTime(60_000);
    expect(sockets).toHaveLength(1);
  });

  test('pairing again replaces the old connection', () => {
    const first = pairAndConnect();
    link.pair({ ...PAIRING, host: '10.0.0.5', wsUrl: 'wss://10.0.0.5:8444/ws', origin: 'https://10.0.0.5:8444' });
    expect(first.closedWith).not.toBeNull();
    expect(last().url).toBe('wss://10.0.0.5:8444/ws');
    expect(status()).toBe('connecting');
  });
});
