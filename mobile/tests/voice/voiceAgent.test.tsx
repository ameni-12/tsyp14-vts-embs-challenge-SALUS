import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { DmsLink } from '../../src/link/DmsLink';
import { LinkProvider } from '../../src/link/LinkContext';
import type { VoiceOut } from '../../src/voice/player';
import { VoiceAgent } from '../../src/voice/VoiceAgent';
import { FakeSocket, stateFrame } from '../protocol/fakeSocket';

jest.mock('expo-audio', () => require('./expoAudioMock').expoAudioMock());

const PAIRING = {
  host: '192.168.1.20',
  port: 8444,
  token: 'AbCdEfGhIjKlMnOpQrStUv',
  wsUrl: 'wss://192.168.1.20:8444/ws',
  origin: 'https://192.168.1.20:8444',
};

class FakeVoice implements VoiceOut {
  said: string[] = [];
  stopped = 0;
  released = 0;
  constructor(private readonly hasClips = true) {}
  say(line: string, lang: string): boolean {
    this.said.push(`${lang}/${line}`);
    return this.hasClips;
  }
  stop(): void {
    this.stopped += 1;
  }
  release(): void {
    this.released += 1;
  }
  playUrl(url: string): boolean {
    this.said.push(`url:${url}`);
    return true;
  }
}

let sockets: FakeSocket[];
let link: DmsLink;
const last = () => sockets[sockets.length - 1];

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

async function laptop(run: () => void): Promise<void> {
  await act(async () => {
    run();
  });
}

async function show(voice: VoiceOut, arabic: Record<string, string> = {}): Promise<FakeSocket> {
  await render(
    <LinkProvider link={link}>
      <VoiceAgent voice={voice} arabic={arabic} />
    </LinkProvider>,
  );
  await laptop(() => {
    link.pair(PAIRING);
    last().open();
    last().receive({ type: 'paired' });
  });
  return last();
}

test('speaks Tunisian first and shows the words', async () => {
  const voice = new FakeVoice();
  const socket = await show(voice);
  await laptop(() => socket.receive(stateFrame('MONITORING')));
  expect(voice.said).toEqual(['tn/L01']);
  expect(screen.getByTestId('voice-words')).toHaveTextContent('SALUS yekhdem. Les capteurs labes.');
});

test('switching to English changes the next line and the words', async () => {
  const voice = new FakeVoice();
  const socket = await show(voice);
  await laptop(() => socket.receive(stateFrame('MONITORING')));
  await fireEvent.press(screen.getByText('English'));
  expect(screen.getByTestId('voice-words')).toHaveTextContent('SALUS is on. Sensors OK.');
  await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: 2 })));
  expect(voice.said).toEqual(['tn/L01', 'en/L10T']);
});

test('muted: ordinary lines are silent, alerts are still spoken', async () => {
  const voice = new FakeVoice();
  const socket = await show(voice);
  await fireEvent.press(screen.getByText('Sound on'));
  expect(voice.stopped).toBe(1);
  await laptop(() => socket.receive(stateFrame('MONITORING')));
  expect(voice.said).toEqual([]);
  expect(screen.getByText('Muted')).toBeOnTheScreen();
  await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: 2 })));
  expect(voice.said).toEqual(['tn/L10T']);
});

test('with no recording yet, the words are shown and the screen says so', async () => {
  const voice = new FakeVoice(false);
  const socket = await show(voice);
  await laptop(() => socket.receive(stateFrame('MONITORING')));
  expect(screen.getByText('No recording for this line yet')).toBeOnTheScreen();
});

test('Arabic script for Tunisian when chosen', async () => {
  const voice = new FakeVoice();
  const socket = await show(voice, { L01: 'سالوس يخدم.' });
  await laptop(() => socket.receive(stateFrame('MONITORING')));
  await fireEvent.press(screen.getByText('Latin'));
  expect(screen.getByTestId('voice-words')).toHaveTextContent('سالوس يخدم.');
});

test('the voice never sends anything to the laptop', async () => {
  const voice = new FakeVoice();
  const socket = await show(voice);
  const before = socket.sent.filter((f) => !f.includes('"ping"')).length;
  await laptop(() => socket.receive(stateFrame('MONITORING')));
  await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: 2 })));
  await laptop(() => socket.receive(stateFrame('VERIFICATION', { challenge_id: 2 })));
  await laptop(() => socket.receive(stateFrame('STOPPED', { first_aid: 'C1_CARDIAC' })));
  expect(socket.sent.filter((f) => !f.includes('"ping"')).length).toBe(before);
});
