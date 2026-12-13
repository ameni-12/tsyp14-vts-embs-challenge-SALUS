// A stand-in for expo-audio (native code). The recorder is shared so a test can check it.

export const fakeRecorder = {
  uri: 'file:///cache/talk.m4a' as string | null,
  recording: false,
  metering: -40 as number | undefined,
  options: null as unknown,
  getStatus: jest.fn((): { metering: number | undefined } => ({ metering: fakeRecorder.metering })),
  prepareToRecordAsync: jest.fn(async () => undefined),
  record: jest.fn(() => {
    fakeRecorder.recording = true;
  }),
  stop: jest.fn(async () => {
    fakeRecorder.recording = false;
  }),
};

export const permission = { granted: true };

export function expoAudioMock() {
  return {
    createAudioPlayer: jest.fn(),
    setAudioModeAsync: jest.fn(() => Promise.resolve()),
    useAudioRecorder: (options: unknown) => {
      fakeRecorder.options = options;
      return fakeRecorder;
    },
    RecordingPresets: { HIGH_QUALITY: {} },
    requestRecordingPermissionsAsync: jest.fn(async () => ({ ...permission })),
  };
}
