import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { DmsLink } from '../../src/link/DmsLink';
import { LinkProvider } from '../../src/link/LinkContext';
import type { FetchLike } from '../../src/voice/assistant';
import type { VoiceOut } from '../../src/voice/player';
import { VoiceAgent } from '../../src/voice/VoiceAgent';
import { FakeSocket, stateFrame } from '../protocol/fakeSocket';
import { fakeRecorder, permission } from './expoAudioMock';

jest.mock('expo-audio', () => require('./expoAudioMock').expoAudioMock());
const audio = jest.requireMock('expo-audio') as { setAudioModeAsync: jest.Mock };

const TOKEN = 'AbCdEfGhIjKlMnOpQrStUv';
const PAIRING = {
  host: '192.168.1.20',
  port: 8444,
  token: TOKEN,
  wsUrl: 'wss://192.168.1.20:8444/ws',
  origin: 'https://192.168.1.20:8444',
};
const AUDIO = '/assistant/audio/AbCdEfGhIjKlMnOpQrStUv';

class FakeVoice implements VoiceOut {
  played: string[] = [];
  stops = 0;
  say(line: string, lang: string): boolean {
    this.played.push(`${lang}/${line}`);
    return true;
  }
  playUrl(url: string, headers: Record<string, string>): boolean {
    this.played.push(`url:${url}|${headers.Authorization}`);
    return true;
  }
  stop(): void {
    this.stops += 1;
  }
  release(): void {}
}

/** A laptop whose answer the test controls; `release` lets a held answer through. */
function laptopAssistant(answer: { status: number; body: unknown }) {
  const posts: { url: string; headers: Record<string, string> }[] = [];
  let release: () => void = () => undefined;
  let held = false;
  const fetchImpl: FetchLike = async (url, init) => {
    if (url.startsWith('file:')) return { status: 200, json: async () => null, blob: async () => 'BLOB' };
    posts.push({ url, headers: init.headers });
    if (held) await new Promise<void>((resolve) => { release = resolve; });
    return { status: answer.status, json: async () => answer.body, blob: async () => null };
  };
  return { fetchImpl, posts, hold: () => { held = true; }, release: () => release() };
}

let link: DmsLink;
let socket: FakeSocket;

beforeEach(() => {
  jest.useFakeTimers();
  permission.granted = true;
  fakeRecorder.recording = false;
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

async function show(voice: VoiceOut, fetchImpl: FetchLike) {
  await render(
    <LinkProvider link={link}>
      <VoiceAgent voice={voice} arabic={{}} fetchImpl={fetchImpl} />
    </LinkProvider>,
  );
  await laptop(() => {
    link.pair(PAIRING);
    socket.open();
    socket.receive({ type: 'paired' });
    socket.receive(stateFrame('MONITORING'));
  });
}

async function agreeAndTalk() {
  await fireEvent.press(screen.getByText('Assistant off'));
  await fireEvent.press(screen.getByText('I agree'));
  await fireEvent.press(screen.getByLabelText('Talk to SALUS'));
  expect(fakeRecorder.recording).toBe(true);
  await fireEvent.press(screen.getByLabelText('Send to SALUS'));
}

test('off until the driver agrees; then talk, send, and hear the answer', async () => {
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'chniya el jaw?', say: 'El jaw [pause] behi.', audio: AUDIO } });
  await show(voice, lap.fetchImpl);
  expect(screen.queryByLabelText('Talk to SALUS')).toBeNull();
  await agreeAndTalk();
  expect(lap.posts[0].url).toBe('https://192.168.1.20:8445/assistant/turn');
  expect(lap.posts[0].headers.Authorization).toBe(`Bearer ${TOKEN}`);
  expect(voice.played).toContain(`url:https://192.168.1.20:8445${AUDIO}|Bearer ${TOKEN}`);
  expect(screen.getByTestId('voice-words')).toHaveTextContent('El jaw behi.');
  expect(screen.getByTestId('voice-heard')).toHaveTextContent('You: chniya el jaw?');
});

test('voice down at the laptop: the answer is shown to read and nothing is played', async () => {
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'ahla', say: 'Ahla [pause] bik.', audio: null } });
  await show(voice, lap.fetchImpl);
  await agreeAndTalk();
  expect(voice.played.filter((p) => p.startsWith('url:'))).toEqual([]);
  expect(screen.getByTestId('voice-words')).toHaveTextContent('Ahla bik. (voice unavailable, read only)');
});

test('iPhone: the audio mode is always sent whole, so silent mode stays on around recording', async () => {
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'ahla', say: 'Ahla.', audio: AUDIO } });
  await show(voice, lap.fetchImpl);
  audio.setAudioModeAsync.mockClear();
  await agreeAndTalk();
  const modes = audio.setAudioModeAsync.mock.calls.map(([mode]) => mode);
  expect(modes.map((m) => m.allowsRecording)).toEqual([true, false]);
  for (const mode of modes) {
    expect(mode).toMatchObject({ playsInSilentMode: true, interruptionMode: 'duckOthers' });
  }
});

test('a fixed line from the laptop is played from the recordings', async () => {
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: 'ana mridh', line: 'L50' } });
  await show(voice, lap.fetchImpl);
  await agreeAndTalk();
  expect(voice.played).toContain('tn/L50');
});

test('an alert during the turn: the answer is never played and Talk disappears', async () => {
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 200, body: { kind: 'say', heard: 'x', say: 'Late answer', audio: AUDIO } });
  lap.hold();
  await show(voice, lap.fetchImpl);
  await agreeAndTalk();
  await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: 4 })));
  await laptop(() => lap.release());
  expect(voice.played.some((p) => p.startsWith('url:'))).toBe(false);
  expect(voice.played).toContain('tn/L10T');
  expect(screen.queryByLabelText('Talk to SALUS')).toBeNull();
  expect(screen.queryByLabelText('Send to SALUS')).toBeNull();
});

test('an alert while recording throws the recording away and sends nothing', async () => {
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(voice, lap.fetchImpl);
  await fireEvent.press(screen.getByText('Assistant off'));
  await fireEvent.press(screen.getByText('I agree'));
  await fireEvent.press(screen.getByLabelText('Talk to SALUS'));
  await laptop(() => socket.receive(stateFrame('SUSPECT')));
  expect(fakeRecorder.recording).toBe(false);
  await laptop(() => jest.advanceTimersByTime(9000));
  expect(lap.posts).toEqual([]);
});

test('recording stops by itself after 8 seconds and is sent', async () => {
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 200, body: { kind: 'line', heard: '', line: 'L57' } });
  await show(voice, lap.fetchImpl);
  await fireEvent.press(screen.getByText('Assistant off'));
  await fireEvent.press(screen.getByText('I agree'));
  await fireEvent.press(screen.getByLabelText('Talk to SALUS'));
  for (let i = 0; i < 16; i += 1) {
    // the laptop keeps sending heartbeats, so the link stays live for the 8 s
    await laptop(() => {
      jest.advanceTimersByTime(500);
      socket.receive({ type: 'hb' });
    });
  }
  await laptop(() => undefined); // let the send that the timer started finish
  expect(lap.posts).toHaveLength(1);
});

test('no microphone permission: says so, alerts unaffected', async () => {
  permission.granted = false;
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 200, body: null });
  await show(voice, lap.fetchImpl);
  await fireEvent.press(screen.getByText('Assistant off'));
  await fireEvent.press(screen.getByText('I agree'));
  await fireEvent.press(screen.getByLabelText('Talk to SALUS'));
  expect(screen.getByTestId('voice-words')).toHaveTextContent(/Microphone not allowed/);
  expect(lap.posts).toEqual([]);
});

test('no internet: says so and plays nothing', async () => {
  const voice = new FakeVoice();
  const lap = laptopAssistant({ status: 503, body: { kind: 'unavailable' } });
  await show(voice, lap.fetchImpl);
  await agreeAndTalk();
  expect(screen.getByTestId('voice-words')).toHaveTextContent(/unavailable/);
  expect(voice.played.some((p) => p.startsWith('url:'))).toBe(false);
});
