// The real microphone wrapper (expo-audio stand-in): metering on, recording allowed only while
// listening, and the iPhone audio mode always sent whole.

import { renderHook } from '@testing-library/react-native';

import { type Mic, useExpoMic } from '../../src/voice/mic';
import { fakeRecorder, permission } from './expoAudioMock';

jest.mock('expo-audio', () => require('./expoAudioMock').expoAudioMock());
const audio = jest.requireMock('expo-audio') as { setAudioModeAsync: jest.Mock };

let mic: Mic;

beforeEach(async () => {
  permission.granted = true;
  fakeRecorder.recording = false;
  fakeRecorder.metering = -40;
  audio.setAudioModeAsync.mockClear();
  mic = (await renderHook(() => useExpoMic())).result.current;
});

test('metering is switched on', () => {
  expect(fakeRecorder.options).toMatchObject({ isMeteringEnabled: true });
});

test('records with recording allowed, then switches recording off again', async () => {
  expect(await mic.start()).toBe('ok');
  expect(fakeRecorder.recording).toBe(true);
  expect(mic.level()).toBe(-40);
  expect(await mic.stop()).toBe(fakeRecorder.uri);
  expect(mic.level()).toBeNull();
  const modes = audio.setAudioModeAsync.mock.calls.map(([mode]) => mode);
  expect(modes.map((m) => m.allowsRecording)).toEqual([true, false]);
  for (const mode of modes) expect(mode).toMatchObject({ playsInSilentMode: true, interruptionMode: 'duckOthers' });
});

test('no permission: nothing is recorded', async () => {
  permission.granted = false;
  expect(await mic.start()).toBe('denied');
  expect(fakeRecorder.recording).toBe(false);
  expect(await mic.stop()).toBeNull();
});

test('a level the recorder cannot give counts as none', async () => {
  await mic.start();
  fakeRecorder.metering = undefined;
  expect(mic.level()).toBeNull();
});
