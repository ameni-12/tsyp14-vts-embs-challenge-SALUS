// Hands-free talk in driving mode: listen, notice speech, send when the driver stops, play the
// answer, listen again; never during an alert, never to its own voice.

import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { DmsLink } from '../../src/link/DmsLink';
import { LinkProvider } from '../../src/link/LinkContext';
import type { FetchLike } from '../../src/voice/assistant';
import { forgetConsent, RETRY_MISSING_MS, START_MAX_MS } from '../../src/voice/HandsFree';
import type { Mic, MicStart } from '../../src/voice/mic';
import type { VoiceOut } from '../../src/voice/player';
import { TURN } from '../../src/voice/turnDetector';
import { VoiceAgent } from '../../src/voice/VoiceAgent';
import { FakeSocket, stateFrame } from '../protocol/fakeSocket';

jest.mock('expo-audio', () => require('./expoAudioMock').expoAudioMock());

const TOKEN = 'AbCdEfGhIjKlMnOpQrStUv';
const PAIRING = {
  host: '192.168.1.20',
  port: 8444,
  token: TOKEN,
  wsUrl: 'wss://192.168.1.20:8444/ws',
  origin: 'https://192.168.1.20:8444',
};
const AUDIO = '/assistant/audio/AbCdEfGhIjKlMnOpQrStUv';
const QUIET = -55;
const TALK = -20;

class FakeVoice implements VoiceOut {
  played: string[] = [];
  stops = 0;
  playing = false;
  loads = false; // true: a reply takes a while to download before it plays
  clips = new Set(['tn/L10T', 'tn/L50', 'tn/L57']);
  say(line: string, lang: string): boolean {
    if (!this.clips.has(`${lang}/${line}`)) return false;
    this.played.push(`${lang}/${line}`);
    return true;
  }
  playUrl(url: string, headers: Record<string, string>): boolean {
    this.played.push(`url:${url}|${headers.Authorization}`);
    this.playing = !this.loads;
    return true;
  }
  isPlaying(): boolean {
    return this.playing;
  }
  stop(): void {
    this.stops += 1;
    this.playing = false;
  }
  release(): void {}
}

class FakeMic implements Mic {
  db = QUIET;
  on = false;
  starts = 0;
  answer: MicStart = 'ok';
  async start(): Promise<MicStart> {
    this.starts += 1;
    if (this.answer === 'ok') this.on = true;
    return this.answer;
  }
  async stop(): Promise<string | null> {
    const was = this.on;
    this.on = false;
    return was ? `file:///cache/turn-${this.starts}.m4a` : null;
  }
  level(): number | null {
    return this.on ? this.db : null;
  }
}

/** A laptop assistant whose answers the test controls; `release` lets a held answer through. */
function laptopAssistant(answer: { status: number; body: unknown }, running = true) {
  const turns: { url: string; headers: Record<string, string> }[] = [];
  let release: () => void = () => undefined;
  let held = false;
  const fetchImpl: FetchLike = async (url, init) => {
    if (url.startsWith('file:')) return { status: 200, json: async () => null, blob: async () => 'BLOB' };
    if (url.endsWith('/assistant/status')) {
      if (!running) throw new Error('connection refused');
      return { status: 200, json: async () => ({ open: true }), blob: async () => null };
    }
    turns.push({ url, headers: init.headers });
    if (held) await new Promise<void>((resolve) => { release = resolve; });
    return { status: answer.status, json: async () => answer.body, blob: async () => null };
  };
  return { fetchImpl, turns, hold: () => { held = true; }, release: () => release() };
}

let link: DmsLink;
let socket: FakeSocket;
let mic: FakeMic;
let voice: FakeVoice;

beforeEach(() => {
  jest.useFakeTimers();
  forgetConsent();
  mic = new FakeMic();
  voice = new FakeVoice();
  link = new DmsLink({
    createSocket: (url, origin) => {
      socket = new FakeSocket(url, origin);
      return socket;
    },
    now: () => jest.now(),
  });
});

afterEach(() => {
  link.unpair();
  jest.useRealTimers();
});

const laptop = async (run: () => void) => {
  await act(async () => {
    run();
  });
};

/** Lets `ms` pass at the given microphone level; the laptop keeps the link alive meanwhile. */
async function pass(ms: number, db = mic.db) {
  mic.db = db;
  for (let t = 0; t < ms; t += TURN.pollMs) {
    await laptop(() => {
      jest.advanceTimersByTime(TURN.pollMs);
      if (t % 500 === 0) socket.receive({ type: 'hb' });
    });
  }
}

async function show(fetchImpl: FetchLike, agree = true) {
  await render(
    <LinkProvider link={link}>
      <VoiceAgent voice={voice} arabic={{}} fetchImpl={fetchImpl} mic={mic} />
    </LinkProvider>,
  );
  await laptop(() => {
    link.pair(PAIRING);
    socket.open();
    socket.receive({ type: 'paired' });
    socket.receive(stateFrame('MONITORING'));
  });
  if (agree) await fireEvent.press(screen.getByText('Start talking hands-free'));
  await pass(300);
}

/** The driver says a sentence and stops. */
async function sayASentence() {
  await pass(1500, TALK);
  await pass(TURN.endSilenceMs + 400, QUIET);
}

test('asks once, then listens without any button', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(lap.fetchImpl, false);
  expect(screen.getByTestId('handsfree-consent')).toBeTruthy();
  expect(mic.starts).toBe(0);
  await fireEvent.press(screen.getByText('Start talking hands-free'));
  await pass(300);
  expect(mic.on).toBe(true);
  expect(screen.getByTestId('handsfree-label')).toHaveTextContent(/Listening/);
});

test('talk, pause: the sentence is sent, the answer played, and it listens again', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'chniya el jaw?', say: 'El jaw [pause] behi.', audio: AUDIO } });
  await show(lap.fetchImpl);
  await pass(1000, TALK);
  expect(screen.getByTestId('handsfree-label')).toHaveTextContent(/hearing you/);
  await pass(TURN.endSilenceMs + 400, QUIET);
  expect(lap.turns).toHaveLength(1);
  expect(lap.turns[0].url).toBe('https://192.168.1.20:8445/assistant/turn');
  expect(lap.turns[0].headers.Authorization).toBe(`Bearer ${TOKEN}`);
  expect(voice.played).toContain(`url:https://192.168.1.20:8445${AUDIO}|Bearer ${TOKEN}`);
  expect(screen.getByTestId('voice-words')).toHaveTextContent('El jaw behi.');
  expect(screen.getByTestId('voice-heard')).toHaveTextContent('You: chniya el jaw?');
  expect(screen.getByTestId('handsfree-label')).toHaveTextContent(/speaking/);
  voice.playing = false; // the reply ends
  await pass(800);
  expect(mic.on).toBe(true);
  expect(screen.getByTestId('handsfree-label')).toHaveTextContent(/Listening/);
});

test('it never hears its own voice: loud sound while SALUS speaks is no turn', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(lap.fetchImpl);
  voice.playing = true; // a recorded line plays through the speaker
  await sayASentence();
  expect(lap.turns).toEqual([]);
});

test('tapping the orb interrupts SALUS and listens again', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'x', say: 'A long answer.', audio: AUDIO } });
  await show(lap.fetchImpl);
  await sayASentence();
  expect(voice.playing).toBe(true);
  await fireEvent.press(screen.getByTestId('handsfree-orb'));
  await pass(800);
  expect(voice.stops).toBeGreaterThan(0);
  expect(screen.getByTestId('handsfree-label')).toHaveTextContent(/Listening/);
});

test('a knock or a cough is not sent', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(lap.fetchImpl);
  await pass(300, TALK);
  await pass(TURN.endSilenceMs + 400, QUIET);
  expect(lap.turns).toEqual([]);
});

test('no assistant on the laptop: says so, does not record, and checks again later', async () => {
  const lap = laptopAssistant({ status: 200, body: null }, false);
  await show(lap.fetchImpl);
  expect(screen.getByTestId('handsfree-label')).toHaveTextContent(/not running on the laptop/);
  expect(mic.starts).toBe(0);
  await pass(RETRY_MISSING_MS + 200);
  expect(mic.starts).toBe(0);
});

test('an alert during the turn: the answer is never played and talk disappears', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'x', say: 'Late answer', audio: AUDIO } });
  lap.hold();
  await show(lap.fetchImpl);
  await sayASentence();
  await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: 4 })));
  await laptop(() => lap.release());
  expect(voice.played.some((p) => p.startsWith('url:'))).toBe(false);
  expect(voice.played).toContain('tn/L10T');
  expect(screen.queryByTestId('handsfree-orb')).toBeNull();
});

test('an alert while the driver talks throws the recording away and sends nothing', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(lap.fetchImpl);
  await pass(800, TALK);
  await laptop(() => socket.receive(stateFrame('SUSPECT')));
  expect(mic.on).toBe(false);
  await pass(3000, QUIET);
  expect(lap.turns).toEqual([]);
});

test('back to normal driving after an alert: it listens again by itself', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(lap.fetchImpl);
  await laptop(() => socket.receive(stateFrame('SUSPECT')));
  expect(mic.on).toBe(false);
  await laptop(() => socket.receive(stateFrame('MONITORING')));
  await pass(300);
  expect(mic.on).toBe(true);
});

test('the microphone can be switched off and on', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(lap.fetchImpl);
  await fireEvent.press(screen.getByLabelText('Turn the microphone off'));
  await pass(200);
  expect(mic.on).toBe(false);
  await sayASentence();
  expect(lap.turns).toEqual([]);
  await fireEvent.press(screen.getByLabelText('Turn the microphone on'));
  await pass(300);
  expect(mic.on).toBe(true);
});

test('no microphone permission: says so, alerts unaffected', async () => {
  mic.answer = 'denied';
  const lap = laptopAssistant({ status: 200, body: null });
  await show(lap.fetchImpl);
  expect(screen.getByTestId('handsfree-label')).toHaveTextContent(/Microphone not allowed/);
  expect(lap.turns).toEqual([]);
});

test('voice down at the laptop: the answer is shown to read and it listens again', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'ahla', say: 'Ahla [pause] bik.', audio: null } });
  await show(lap.fetchImpl);
  await sayASentence();
  expect(voice.played.filter((p) => p.startsWith('url:'))).toEqual([]);
  expect(screen.getByTestId('voice-words')).toHaveTextContent('Ahla bik. (voice unavailable, read only)');
  await pass(300);
  expect(mic.on).toBe(true);
});

test('a fixed line from the laptop is played from the recordings', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: 'ana mridh', line: 'L50' } });
  await show(lap.fetchImpl);
  await sayASentence();
  expect(voice.played).toContain('tn/L50');
});

test('no internet: says so and plays nothing', async () => {
  const lap = laptopAssistant({ status: 503, body: { kind: 'unavailable' } });
  await show(lap.fetchImpl);
  await sayASentence();
  expect(screen.getByTestId('voice-words')).toHaveTextContent(/unavailable/);
  expect(voice.played.some((p) => p.startsWith('url:'))).toBe(false);
});

test('a reply that takes a while to download is not cut off by listening again', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'x', say: 'Slow answer.', audio: AUDIO } });
  await show(lap.fetchImpl);
  voice.loads = true;
  await sayASentence();
  await pass(2000); // still downloading over Wi-Fi
  expect(mic.on).toBe(false); // recording again now would cut the voice off on an iPhone
  expect(screen.getByTestId('handsfree-label')).toHaveTextContent(/speaking/);
  voice.playing = true; // it starts
  await pass(1000);
  voice.playing = false; // and ends
  await pass(500);
  expect(mic.on).toBe(true);
});

test('a reply that never starts playing: it gives up and listens again', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'x', say: 'Lost answer.', audio: AUDIO } });
  await show(lap.fetchImpl);
  voice.loads = true;
  await sayASentence();
  await pass(START_MAX_MS + 500);
  expect(mic.on).toBe(true);
});

test('tapping the orb while a reply is still downloading listens again at once', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'x', say: 'Slow answer.', audio: AUDIO } });
  await show(lap.fetchImpl);
  voice.loads = true;
  await sayASentence();
  await fireEvent.press(screen.getByTestId('handsfree-orb'));
  await pass(500);
  expect(mic.on).toBe(true);
});

test('a fixed line with no recording in this language falls back to the Tunisian one', async () => {
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(lap.fetchImpl);
  await fireEvent.press(screen.getByText('English'));
  await sayASentence();
  expect(voice.played).toContain('tn/L57');
});
