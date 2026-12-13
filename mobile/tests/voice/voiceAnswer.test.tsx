// Answering an alert by saying the code digit: the strict word reader, the link's limits, and
// the voice agent listening only inside an alert, after its own prompt, when switched on.

import { act, fireEvent, render, screen } from '@testing-library/react-native';

import { DmsLink } from '../../src/link/DmsLink';
import { LinkProvider } from '../../src/link/LinkContext';
import { answerFrom, type DigitListener, digitFrom, type Heard } from '../../src/voice/digits';
import type { VoiceOut } from '../../src/voice/player';
import { LISTEN_AFTER_MS, VoiceAgent } from '../../src/voice/VoiceAgent';
import { FakeSocket, stateFrame } from '../protocol/fakeSocket';

jest.mock('expo-audio', () => require('./expoAudioMock').expoAudioMock());

describe('digitFrom: one short utterance naming exactly one digit', () => {
  test.each([
    ['khamsa', 5], ['Zouz', 2], ['tes3a', 9], ['ey, sab3a', 7], ['sept', 7], ['five', 5],
    ['خمسة', 5], ['ثمانية', 8], ['٤', 4], ['6', 6], ['thmanya.', 8],
  ])('%s -> %i', (text, digit) => {
    expect(digitFrom(text)).toBe(digit);
  });

  test.each([
    '', 'labes', 'ey', 'ça va', 'OK', 'aah', // sound or agreement is not an answer
    'khamsa wala setta', 'five six', // two digits
    'wa7ed', 'one', '1', '0', // never a code
    'ana labes w el karhba mrigla tawa khamsa', // a sentence (radio, passenger)
    'x'.repeat(41),
  ])('%p -> nothing', (text) => {
    expect(digitFrom(text)).toBeNull();
  });

  test('a low-confidence word does not count', () => {
    expect(answerFrom({ text: 'khamsa', confidence: 0.4 })).toBeNull();
    expect(answerFrom({ text: 'khamsa', confidence: 0.9 })).toBe(5);
    expect(answerFrom({ text: 'khamsa', confidence: Number.NaN })).toBeNull();
    expect(answerFrom(null)).toBeNull();
  });
});

const PAIRING = {
  host: '192.168.1.20',
  port: 8444,
  token: 'AbCdEfGhIjKlMnOpQrStUv',
  wsUrl: 'wss://192.168.1.20:8444/ws',
  origin: 'https://192.168.1.20:8444',
};

class FakeVoice implements VoiceOut {
  said: string[] = [];
  say(line: string): boolean {
    this.said.push(line);
    return true;
  }
  playUrl(): boolean {
    return true;
  }
  stop(): void {}
  release(): void {}
}

class FakeListener implements DigitListener {
  readonly available = true;
  calls = 0;
  cancelled = 0;
  private resolve: ((heard: Heard | null) => void) | null = null;
  listen(): Promise<Heard | null> {
    this.calls += 1;
    return new Promise((resolve) => {
      this.resolve = resolve;
    });
  }
  cancel(): void {
    this.cancelled += 1;
    this.hear(null);
  }
  hear(heard: Heard | null): void {
    const resolve = this.resolve;
    this.resolve = null;
    resolve?.(heard);
  }
}

let socket: FakeSocket;
let link: DmsLink;

beforeEach(() => {
  jest.useFakeTimers();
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

const voiceFrames = () => socket.sent.filter((f) => f.includes('voice_response')).map((f) => JSON.parse(f));

async function show(listener: DigitListener, voice = new FakeVoice()) {
  await render(
    <LinkProvider link={link}>
      <VoiceAgent voice={voice} arabic={{}} listener={listener} />
    </LinkProvider>,
  );
  await laptop(() => {
    link.pair(PAIRING);
    socket.open();
    socket.receive({ type: 'paired' });
    socket.receive(stateFrame('MONITORING'));
  });
  return voice;
}

async function alertWithCode(code: number, challenge = 4) {
  await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: challenge, code })));
}

test('off by default: the alert asks for a tap and nothing listens', async () => {
  const listener = new FakeListener();
  const voice = await show(listener);
  await alertWithCode(5);
  await act(async () => jest.advanceTimersByTime(LISTEN_AFTER_MS + 10));
  expect(voice.said).toContain('L10T');
  expect(listener.calls).toBe(0);
});

test('switched on: asks for the digit, listens after the prompt, sends what was heard', async () => {
  const listener = new FakeListener();
  const voice = await show(listener);
  await fireEvent.press(screen.getByText('Voice answer off'));
  await alertWithCode(5);
  expect(voice.said).toContain('L10_5');
  await act(async () => jest.advanceTimersByTime(LISTEN_AFTER_MS - 10));
  expect(listener.calls).toBe(0); // not during its own prompt
  await act(async () => jest.advanceTimersByTime(20));
  expect(listener.calls).toBe(1);
  await act(async () => listener.hear({ text: 'khamsa', confidence: 0.9 }));
  expect(voiceFrames()).toEqual([{ type: 'voice_response', challenge_id: 4, digit: 5 }]);
});

test('a sentence or a groan sends nothing and the screen says to tap', async () => {
  const listener = new FakeListener();
  await show(listener);
  await fireEvent.press(screen.getByText('Voice answer off'));
  await alertWithCode(5);
  await act(async () => jest.advanceTimersByTime(LISTEN_AFTER_MS + 10));
  await act(async () => listener.hear({ text: 'aaah', confidence: 0.95 }));
  expect(voiceFrames()).toEqual([]);
  expect(screen.getByTestId('voice-words')).toHaveTextContent('Tap or steer.');
});

test('the alert ends before the word arrives: listening stops and nothing is sent', async () => {
  const listener = new FakeListener();
  await show(listener);
  await fireEvent.press(screen.getByText('Voice answer off'));
  await alertWithCode(5);
  await act(async () => jest.advanceTimersByTime(LISTEN_AFTER_MS + 10));
  await laptop(() => socket.receive(stateFrame('DECELERATING', { challenge_id: 4 })));
  expect(listener.cancelled).toBeGreaterThan(0);
  expect(voiceFrames()).toEqual([]);
});

test('the link sends at most two spoken answers per challenge, and none outside a challenge', async () => {
  await show(new FakeListener());
  expect(link.respondByVoice(5)).toBe(false); // MONITORING
  await alertWithCode(5);
  expect(link.respondByVoice(1)).toBe(false); // never a code
  expect(link.respondByVoice(3)).toBe(true);
  expect(link.respondByVoice(5)).toBe(true);
  expect(link.respondByVoice(5)).toBe(false);
  await alertWithCode(6, 5);
  expect(link.respondByVoice(6)).toBe(true); // a new challenge, new tries
});

test('a build with no recogniser shows no voice-answer switch', async () => {
  await render(
    <LinkProvider link={link}>
      <VoiceAgent voice={new FakeVoice()} arabic={{}} />
    </LinkProvider>,
  );
  expect(screen.queryByText('Voice answer off')).toBeNull();
});
