// Spoken answer to an alert: the driver says the code digit (2 to 9) the laptop drew. This file
// turns what an on-phone recogniser heard into that digit, or into nothing. It is strict on
// purpose: anything but one short utterance naming exactly one digit is not an answer, because
// a groan, the radio or a passenger's sentence must never cancel an alert
// (docs/voice-agent-plan.md 3.1 rule 5 and 3.2).

/** The recogniser on the phone. Speech never leaves the phone on this path. */
export interface DigitListener {
  /** False when this build has no on-device recogniser (Expo Go): the alert asks for a tap. */
  readonly available: boolean;
  /** Asks for the permission and checks a language is installed; false: cannot be used. */
  enable?(): Promise<boolean>;
  /** Listens once for up to `ms`; resolves with what was heard, or null (silence, error). */
  listen(options: { lang: 'tn' | 'en'; ms: number }): Promise<Heard | null>;
  /** Stops listening at once; a pending listen() resolves null. */
  cancel(): void;
}

export interface Heard {
  text: string;
  confidence: number | null; // 0..1 as the recogniser reports it; null when it does not say
}

export const NO_LISTENER: DigitListener = {
  available: false,
  listen: async () => null,
  cancel: () => undefined,
};

/** Below this the word is not trusted. To be fixed by the benchmark (plan, B1); until then strict. */
export const MIN_CONFIDENCE = 0.6;
const MAX_WORDS = 3; // "zouz", "ey, khamsa", "five please": short answers only
const MAX_CHARS = 40;

// Tunisian (Latin and Arabic script), French and English. 0 and 1 are never codes.
const WORDS: Readonly<Record<string, number>> = {
  // 2
  zouz: 2, zoz: 2, thnin: 2, tnin: 2, ithnin: 2, deux: 2, two: 2, 'زوز': 2, 'اثنين': 2, 'ثنين': 2, 'إثنين': 2,
  // 3
  tlatha: 3, tleta: 3, tletha: 3, thletha: 3, trois: 3, three: 3, 'ثلاثة': 3, 'ثلاثه': 3, 'تلاتة': 3,
  // 4
  arb3a: 4, arba3a: 4, arba: 4, rab3a: 4, quatre: 4, four: 4, 'أربعة': 4, 'اربعة': 4, 'اربعه': 4,
  // 5
  khamsa: 5, khmsa: 5, cinq: 5, five: 5, 'خمسة': 5, 'خمسه': 5,
  // 6
  setta: 6, sitta: 6, six: 6, 'ستة': 6, 'سته': 6,
  // 7
  sab3a: 7, sba3a: 7, sept: 7, seven: 7, 'سبعة': 7, 'سبعه': 7,
  // 8
  thmanya: 8, tmenya: 8, thmenya: 8, tmanya: 8, huit: 8, eight: 8, 'ثمانية': 8, 'ثمنية': 8, 'تمنية': 8,
  // 9
  tes3a: 9, tis3a: 9, tesa: 9, neuf: 9, nine: 9, 'تسعة': 9, 'تسعه': 9,
};

const ARABIC_INDIC = '٠١٢٣٤٥٦٧٨٩';

function digitOf(token: string): number | null {
  if (/^[2-9]$/.test(token)) return Number(token);
  if (token.length === 1 && ARABIC_INDIC.indexOf(token) >= 2) return ARABIC_INDIC.indexOf(token);
  if (/^[01٠١]$/.test(token)) return -1; // a digit, but never a code: makes the answer void
  return WORDS[token] ?? null;
}

/** The one digit named in a short utterance, or null. Two different digits: null. */
export function digitFrom(text: string): number | null {
  if (text.length === 0 || text.length > MAX_CHARS) return null;
  const tokens = text
    .toLowerCase()
    .normalize('NFC')
    .replace(/[ً-ْـ]/g, '') // Arabic short vowels and tatweel
    .split(/[\s,.!?;:،؟]+/)
    .filter((t) => t.length > 0);
  if (tokens.length === 0 || tokens.length > MAX_WORDS) return null;
  const found = new Set<number>();
  for (const token of tokens) {
    const digit = digitOf(token);
    if (digit !== null) found.add(digit);
  }
  if (found.size !== 1) return null;
  const [digit] = [...found];
  return digit >= 2 && digit <= 9 ? digit : null;
}

/** What a recogniser result counts as: a digit to send, or nothing. */
export function answerFrom(heard: Heard | null): number | null {
  if (heard === null) return null;
  if (heard.confidence === null) {
    // Some recognisers give no confidence: then only a single word on its own counts.
    return heard.text.trim().split(/\s+/).length === 1 ? digitFrom(heard.text) : null;
  }
  return heard.confidence >= MIN_CONFIDENCE ? digitFrom(heard.text) : null;
}

/** Hints for the recogniser: the words it should expect. */
export const DIGIT_WORDS: string[] = Object.keys(WORDS);
