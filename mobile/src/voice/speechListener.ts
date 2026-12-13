// The phone's own speech recogniser (expo-speech-recognition), used only to hear the code digit
// in an alert. Recognition is required to run on the phone (requiresOnDeviceRecognition): if the
// phone cannot do that for any of our languages, it is not used and the alert asks for a tap.
// The native part is loaded optionally, so Expo Go (which lacks it) simply has no listener.

import { requireOptionalNativeModule } from 'expo';

import { type DigitListener, DIGIT_WORDS, type Heard, NO_LISTENER } from './digits';

interface Alternative {
  transcript: string;
  confidence: number; // 0..1, or -1 when the recogniser does not say
}
interface Subscription {
  remove(): void;
}
/** The part of the native module this file uses (see node_modules/expo-speech-recognition). */
export interface SpeechNative {
  start(options: Record<string, unknown>): void;
  abort(): void;
  isRecognitionAvailable(): boolean;
  supportsOnDeviceRecognition(): boolean;
  requestPermissionsAsync(): Promise<{ granted: boolean }>;
  getSupportedLocales(options: Record<string, unknown>): Promise<{ locales: string[]; installedLocales: string[] }>;
  addListener(event: 'result', listener: (e: { isFinal: boolean; results: Alternative[] }) => void): Subscription;
  addListener(event: 'error' | 'end', listener: (e: unknown) => void): Subscription;
}

/** Tunisian is not offered on phones; Maghreb Arabic first, then any Arabic, then French. */
const LOCALES: Readonly<Record<'tn' | 'en', readonly string[]>> = {
  tn: ['ar-TN', 'ar-DZ', 'ar-MA', 'ar-SA', 'ar-EG', 'ar-AE', 'ar', 'fr-FR'],
  en: ['en-US', 'en-GB', 'en'],
};

/** The first of our locales this phone can recognise offline, or null. */
export function pickLocale(lang: 'tn' | 'en', installed: readonly string[]): string | null {
  const have = new Set(installed.map((l) => l.replace('_', '-').toLowerCase()));
  for (const wanted of LOCALES[lang]) {
    if (have.has(wanted.toLowerCase())) return wanted;
    const prefix = [...have].find((l) => l.startsWith(`${wanted.toLowerCase()}-`));
    if (wanted.length === 2 && prefix !== undefined) return prefix;
  }
  return null;
}

export function createSpeechListener(
  native: SpeechNative | null = requireOptionalNativeModule<SpeechNative>('ExpoSpeechRecognition'),
): DigitListener {
  if (native === null) return NO_LISTENER;
  let available = false;
  try {
    available = native.isRecognitionAvailable() && native.supportsOnDeviceRecognition();
  } catch {
    available = false;
  }
  if (!available) return NO_LISTENER;

  const locales = new Map<'tn' | 'en', string | null>();
  let finish: ((heard: Heard | null) => void) | null = null;

  const localeFor = async (lang: 'tn' | 'en'): Promise<string | null> => {
    if (!locales.has(lang)) {
      try {
        const { installedLocales } = await native.getSupportedLocales({});
        locales.set(lang, pickLocale(lang, installedLocales));
      } catch {
        locales.set(lang, null);
      }
    }
    return locales.get(lang) ?? null;
  };

  return {
    available: true,

    async enable() {
      try {
        const permission = await native.requestPermissionsAsync();
        return permission.granted && (await localeFor('tn')) !== null;
      } catch {
        return false;
      }
    },

    async listen({ lang, ms }) {
      finish?.(null);
      const locale = await localeFor(lang);
      if (locale === null) return null;
      return new Promise<Heard | null>((resolve) => {
        const subscriptions: Subscription[] = [];
        let timer: ReturnType<typeof setTimeout> | null = null;
        const done = (heard: Heard | null) => {
          if (finish !== done) return;
          finish = null;
          if (timer !== null) clearTimeout(timer);
          for (const s of subscriptions) s.remove();
          resolve(heard);
        };
        finish = done;
        subscriptions.push(
          native.addListener('result', (event) => {
            if (!event.isFinal) return;
            done(bestOf(event.results));
          }),
          native.addListener('error', () => done(null)),
          native.addListener('end', () => done(null)),
        );
        timer = setTimeout(() => {
          try {
            native.abort();
          } catch {
            // already stopped
          }
          done(null);
        }, ms);
        try {
          native.start({
            lang: locale,
            requiresOnDeviceRecognition: true, // nothing heard in an alert leaves the phone
            interimResults: false,
            maxAlternatives: 3,
            continuous: false,
            addsPunctuation: false,
            contextualStrings: DIGIT_WORDS,
          });
        } catch {
          done(null);
        }
      });
    },

    cancel() {
      if (finish === null) return;
      try {
        native.abort();
      } catch {
        // already stopped
      }
      finish(null);
    },
  };
}

/** The recogniser's best guess only: a lower guess that happens to name a digit is not used. */
function bestOf(results: readonly Alternative[]): Heard | null {
  if (results.length === 0) return null;
  const toHeard = (a: Alternative): Heard => ({
    text: a.transcript,
    confidence: a.confidence >= 0 ? a.confidence : null,
  });
  return toHeard(results[0]);
}
