// The on-phone recogniser adapter, with a fake native module: offline only, our languages only,
// one guess, and always finished (result, error, end, timeout or cancel).

import { answerFrom } from '../../src/voice/digits';
import { createSpeechListener, pickLocale, type SpeechNative } from '../../src/voice/speechListener';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Handler = (event: any) => void;

class FakeNative implements SpeechNative {
  started: Record<string, unknown>[] = [];
  aborted = 0;
  handlers = new Map<string, Set<Handler>>();
  constructor(
    private readonly onDevice = true,
    private readonly installed: string[] = ['ar-SA', 'en-US'],
    private readonly granted = true,
  ) {}
  start(options: Record<string, unknown>): void {
    this.started.push(options);
  }
  abort(): void {
    this.aborted += 1;
  }
  isRecognitionAvailable(): boolean {
    return true;
  }
  supportsOnDeviceRecognition(): boolean {
    return this.onDevice;
  }
  async requestPermissionsAsync() {
    return { granted: this.granted };
  }
  async getSupportedLocales() {
    return { locales: [...this.installed, 'ar-TN'], installedLocales: this.installed };
  }
  addListener(event: string, listener: Handler) {
    const set = this.handlers.get(event) ?? new Set<Handler>();
    set.add(listener);
    this.handlers.set(event, set);
    return { remove: () => void set.delete(listener) };
  }
  emit(event: string, payload: unknown = null): void {
    for (const h of [...(this.handlers.get(event) ?? [])]) h(payload);
  }
  get listening(): number {
    return [...this.handlers.values()].reduce((n, s) => n + s.size, 0);
  }
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

test('Expo Go (no native part) or no offline recognition: not available', () => {
  expect(createSpeechListener(null).available).toBe(false);
  expect(createSpeechListener(new FakeNative(false)).available).toBe(false);
  expect(createSpeechListener(new FakeNative()).available).toBe(true);
});

test.each([
  ['tn', ['ar-SA', 'fr-FR'], 'ar-SA'],
  ['tn', ['ar_TN'], 'ar-TN'],
  ['tn', ['fr-FR'], 'fr-FR'],
  ['tn', ['de-DE'], null],
  ['en', ['en-GB'], 'en-GB'],
] as const)('locale for %s with %p installed is %p', (lang, installed, locale) => {
  expect(pickLocale(lang, installed)).toBe(locale);
});

test('enable asks permission and needs an installed language', async () => {
  expect(await createSpeechListener(new FakeNative()).enable?.()).toBe(true);
  expect(await createSpeechListener(new FakeNative(true, ['de-DE'])).enable?.()).toBe(false);
  expect(await createSpeechListener(new FakeNative(true, ['ar-SA'], false)).enable?.()).toBe(false);
});

test('listens offline, in an installed locale, and returns the best guess', async () => {
  const native = new FakeNative();
  const listener = createSpeechListener(native);
  const heard = listener.listen({ lang: 'tn', ms: 2500 });
  await flush();
  expect(native.started[0]).toMatchObject({ lang: 'ar-SA', requiresOnDeviceRecognition: true, interimResults: false });
  native.emit('result', { isFinal: false, results: [{ transcript: 'خ', confidence: 0 }] });
  native.emit('result', { isFinal: true, results: [
    { transcript: 'خمسة', confidence: 0.92 },
    { transcript: 'ستة', confidence: 0.4 },
  ] });
  expect(await heard).toEqual({ text: 'خمسة', confidence: 0.92 });
  expect(native.listening).toBe(0); // no listener left behind
});

test('no confidence from the recogniser: only a single word on its own counts', async () => {
  const native = new FakeNative();
  const listener = createSpeechListener(native);
  const heard = listener.listen({ lang: 'tn', ms: 2500 });
  await flush();
  native.emit('result', { isFinal: true, results: [{ transcript: 'khamsa', confidence: -1 }] });
  const result = await heard;
  expect(result).toEqual({ text: 'khamsa', confidence: null });
  expect(answerFrom(result)).toBe(5);
  expect(answerFrom({ text: 'ey khamsa', confidence: null })).toBeNull();
});

test('silence ends at the deadline; errors, end and cancel all resolve null', async () => {
  jest.useFakeTimers();
  try {
    const native = new FakeNative();
    const listener = createSpeechListener(native);
    const timedOut = listener.listen({ lang: 'en', ms: 2500 });
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();
    jest.advanceTimersByTime(2500);
    expect(await timedOut).toBeNull();
    expect(native.aborted).toBe(1);

    for (const event of ['error', 'end']) {
      const pending = listener.listen({ lang: 'en', ms: 2500 });
      for (let i = 0; i < 3; i += 1) await Promise.resolve();
      native.emit(event, { error: 'no-speech' });
      expect(await pending).toBeNull();
    }

    const cancelled = listener.listen({ lang: 'en', ms: 2500 });
    for (let i = 0; i < 3; i += 1) await Promise.resolve();
    listener.cancel();
    expect(await cancelled).toBeNull();
    expect(native.listening).toBe(0);
  } finally {
    jest.useRealTimers();
  }
});

test('no installed language: never starts', async () => {
  const native = new FakeNative(true, ['de-DE']);
  expect(await createSpeechListener(native).listen({ lang: 'tn', ms: 2500 })).toBeNull();
  expect(native.started).toEqual([]);
});
