// Hands-free talk with SALUS during normal driving, the way the big assistants' voice modes
// work: the phone listens, notices when the driver starts talking, sends the sentence about a
// second after they stop, plays the answer, and listens again. No button to press per turn.
//
// Half-duplex on purpose: while SALUS speaks the microphone is ignored, so the phone never
// answers its own voice through the speaker; tapping the orb interrupts SALUS. The driver agrees
// once per app launch (the voice goes to the laptop and from there to Tapra and Gemini), and
// can switch the microphone off at any time. The moment driving stops being normal (`open`
// false) everything stops: the recording is thrown away, the turn in flight is abandoned and its
// answer is never played. Alerts never depend on any of this.

import { useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { colors, space } from '../ui/theme';
import { audioHeaders, checkAssistant, type Endpoint, type FetchLike, sendTurn, shownText } from './assistant';
import type { VoiceLang } from './lines';
import { type Mic, useExpoMic } from './mic';
import type { VoiceOut } from './player';
import { TURN, TurnDetector } from './turnDetector';

export interface Shown {
  words: string; // what SALUS says, or a status
  heard?: string; // what the laptop understood
  line?: string; // a recorded line was played instead (shown by the caller in the right script)
}

export type Phase = 'consent' | 'off' | 'idle' | 'checking' | 'missing' | 'denied'
  | 'listening' | 'hearing' | 'thinking' | 'speaking';

interface Props {
  open: boolean; // live link and normal driving
  endpoint: () => Endpoint | null;
  voice: VoiceOut;
  lang: VoiceLang;
  muted: boolean; // sound off: answers are shown, not played
  onShow: (shown: Shown) => void;
  fetchImpl?: FetchLike; // tests pass a fake
  mic?: Mic; // tests pass a fake
}

export const CONSENT = 'In driving mode SALUS listens hands-free: just talk. What you say goes to this '
  + 'car\'s laptop, which uses Tapra (speech) and Google Gemini (answers) over the internet. Nothing '
  + 'is kept after the answer. Only during normal driving; alerts always use the recorded voice.';
export const RETRY_MISSING_MS = 10000;
// The reply is downloaded from the laptop before it plays. Listening again before it has
// started would switch the iPhone's audio to recording and cut the voice off, so wait for it to
// start (up to START_MAX_MS), then for it to end (up to SPEAK_MAX_MS).
export const START_MAX_MS = 10000;
const SPEAK_MAX_MS = 30000;

let agreedThisLaunch = false; // in memory only, like every setting on this phone
export const forgetConsent = () => {
  agreedThisLaunch = false;
};

const LABEL: Record<Phase, string> = {
  consent: '',
  off: 'Microphone off',
  idle: 'Hands-free talk',
  checking: 'Connecting to the assistant…',
  missing: 'The assistant is not running on the laptop. Alerts still work.',
  denied: 'Microphone not allowed: allow it in Settings. Alerts still work.',
  listening: 'Listening… just talk',
  hearing: 'I\'m hearing you',
  thinking: 'Thinking…',
  speaking: 'SALUS is speaking: tap to interrupt',
};

const levelOf = (db: number | null) => (db === null ? 0 : Math.min(1, Math.max(0, (db + 60) / 50)));

export function HandsFree({ open, endpoint, voice, lang, muted, onShow, fetchImpl, mic: given }: Props) {
  const own = useExpoMic();
  const mic = given ?? own;
  const [agreed, setAgreed] = useState(agreedThisLaunch);
  const [micOn, setMicOn] = useState(true);
  const [phase, setPhaseState] = useState<Phase>('idle');
  const [level, setLevel] = useState(0);
  const stage = useRef<Phase>('idle');
  const generation = useRef(0);
  const timers = useRef(new Set<ReturnType<typeof setTimeout>>());
  const abort = useRef<AbortController | null>(null);
  const checked = useRef(false);
  const interrupted = useRef(false);
  const detector = useRef(new TurnDetector());
  const live = useRef({ endpoint, voice, lang, muted, onShow, mic });
  live.current = { endpoint, voice, lang, muted, onShow, mic };
  const doFetch: FetchLike = fetchImpl ?? (fetch as unknown as FetchLike);

  const setPhase = (next: Phase) => {
    stage.current = next;
    setPhaseState(next);
  };
  const later = (ms: number, run: () => void) => {
    const timer = setTimeout(() => {
      timers.current.delete(timer);
      run();
    }, ms);
    timers.current.add(timer);
  };
  const current = (gen: number) => gen === generation.current;

  const halt = async () => {
    generation.current += 1;
    for (const timer of timers.current) clearTimeout(timer);
    timers.current.clear();
    abort.current?.abort();
    abort.current = null;
    setLevel(0);
    await live.current.mic.stop();
  };

  const listen = async (gen: number) => {
    if (!current(gen)) return;
    const target = live.current.endpoint();
    if (target === null) return setPhase('idle');
    if (!checked.current) {
      setPhase('checking');
      const status = await checkAssistant(target, doFetch);
      if (!current(gen)) return;
      if (status === 'refused') {
        live.current.onShow({ words: 'The laptop refused this phone. Pair again.' });
        return setPhase('idle');
      }
      if (status !== 'open') {
        // not running (no keys on the laptop), or the laptop is not in normal driving yet
        setPhase(status === 'missing' ? 'missing' : 'checking');
        return later(status === 'missing' ? RETRY_MISSING_MS : 2000, () => void listen(gen));
      }
      checked.current = true;
    }
    await record(gen);
  };

  const record = async (gen: number) => {
    if (!current(gen)) return;
    const started = await live.current.mic.start();
    if (!current(gen)) {
      await live.current.mic.stop();
      return;
    }
    if (started === 'denied') return setPhase('denied');
    if (started === 'failed') {
      live.current.onShow({ words: 'Could not start the microphone. Trying again…' });
      return later(5000, () => void record(gen));
    }
    detector.current.reset(Date.now());
    setPhase('listening');
    later(TURN.pollMs, () => tick(gen));
  };

  const tick = (gen: number) => {
    if (!current(gen) || (stage.current !== 'listening' && stage.current !== 'hearing')) return;
    const now = Date.now();
    if (live.current.voice.isPlaying?.() === true) {
      detector.current.reset(now); // a state-change line is playing: do not hear SALUS itself
      setLevel(0);
      return later(TURN.pollMs, () => tick(gen));
    }
    const db = live.current.mic.level();
    setLevel(levelOf(db));
    const event = detector.current.push(db, now);
    if (event === 'turn-end' || event === 'too-long') return void finish(gen);
    if (event === 'idle-restart') return void restart(gen);
    if (event === 'speech-start') setPhase('hearing');
    if (event === 'discard') setPhase('listening');
    later(TURN.pollMs, () => tick(gen));
  };

  const restart = async (gen: number) => {
    await live.current.mic.stop();
    await record(gen);
  };

  const finish = async (gen: number) => {
    if (!current(gen)) return;
    setPhase('thinking');
    setLevel(0);
    const uri = await live.current.mic.stop();
    const target = live.current.endpoint();
    if (!current(gen)) return;
    if (uri === null || target === null) return void record(gen);
    live.current.onShow({ words: '…' });
    const controller = new AbortController();
    abort.current = controller;
    const answer = await sendTurn(target, uri, live.current.lang, doFetch, controller.signal);
    if (!current(gen)) return; // an alert began meanwhile: never play this
    abort.current = null;
    const { voice: out, muted: quiet, onShow: show, lang: now } = live.current;
    switch (answer.kind) {
      case 'say':
        show({
          words: answer.audioUrl === null ? `${shownText(answer.say)} (voice unavailable, read only)` : shownText(answer.say),
          heard: answer.heard,
        });
        if (answer.audioUrl !== null && !quiet && out.playUrl(answer.audioUrl, audioHeaders(target))) return speak(gen);
        return void record(gen);
      case 'line':
        show({ words: '', heard: answer.heard, line: answer.line });
        // a line not yet recorded in this language is played in Tunisian rather than not at all
        if (!quiet && (out.say(answer.line, now) || out.say(answer.line, 'tn'))) return speak(gen);
        return void record(gen);
      case 'busy':
        show({ words: 'One moment…' });
        return later(2500, () => void record(gen));
      case 'refused':
        show({ words: 'The laptop refused this phone. Pair again.' });
        return setPhase('idle');
      case 'unavailable':
        show({ words: 'The assistant is unavailable (no internet?). Alerts still work.' });
        checked.current = false;
        return later(3000, () => void listen(gen));
      case 'closed':
        return undefined;
    }
  };

  /** Waits for SALUS's voice to start and then to end (or to be interrupted), then listens again. */
  const speak = (gen: number) => {
    setPhase('speaking');
    interrupted.current = false;
    const began = Date.now();
    let started = false;
    const wait = () => {
      if (!current(gen)) return;
      const elapsed = Date.now() - began;
      const out = live.current.voice;
      const playing = out.isPlaying?.() ?? false;
      started ||= playing || out.isPlaying === undefined;
      const over = interrupted.current
        || (started && !playing)
        || (!started && elapsed >= START_MAX_MS) // never started: the voice did not come
        || elapsed >= SPEAK_MAX_MS;
      if (!over) return later(200, wait);
      if (playing || !started) out.stop();
      return void record(gen);
    };
    later(200, wait);
  };

  const active = open && agreed && micOn;
  useEffect(() => {
    if (!active) return undefined;
    void listen(generation.current);
    return () => {
      void halt();
    };
  }, [active]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => () => void halt(), []); // eslint-disable-line react-hooks/exhaustive-deps

  const onOrb = () => {
    if (stage.current === 'speaking') {
      interrupted.current = true; // barge in, even while the reply is still downloading
      live.current.voice.stop();
    } else if (stage.current === 'hearing') void finish(generation.current); // send without waiting
  };

  if (!open) return null; // an alert, or no live link: nothing to talk to
  if (!agreed) {
    return (
      <View style={styles.consent} testID="handsfree-consent">
        <Text style={styles.consentText}>{CONSENT}</Text>
        <Pressable
          accessibilityRole="button"
          onPress={() => {
            agreedThisLaunch = true;
            setAgreed(true);
          }}
          style={styles.start}
        >
          <Text style={styles.startText}>Start talking hands-free</Text>
        </Pressable>
      </View>
    );
  }
  const shown: Phase = micOn ? phase : 'off';
  const tone = ORB[shown];
  const scale = 1 + (shown === 'listening' || shown === 'hearing' ? level * 0.35 : 0);
  return (
    <View style={styles.box}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={LABEL[shown]}
        accessibilityLiveRegion="polite"
        testID="handsfree-orb"
        onPress={onOrb}
        style={[styles.orb, { backgroundColor: tone, transform: [{ scale }] }]}
      >
        <View style={[styles.core, shown === 'thinking' && styles.coreThinking]} />
      </Pressable>
      <Text style={styles.label} testID="handsfree-label">{LABEL[shown]}</Text>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={micOn ? 'Turn the microphone off' : 'Turn the microphone on'}
        onPress={() => setMicOn(!micOn)}
        style={[styles.mic, !micOn && styles.micOff]}
      >
        <Text style={[styles.micText, !micOn && styles.micTextOff]}>{micOn ? 'Mic on' : 'Mic off'}</Text>
      </Pressable>
    </View>
  );
}

const ORB: Record<Phase, string> = {
  consent: colors.secondary,
  off: '#9ca3af',
  idle: '#9ca3af',
  checking: '#9ca3af',
  missing: colors.warning,
  denied: colors.warning,
  listening: colors.accent,
  hearing: colors.ok,
  thinking: colors.preview,
  speaking: '#155E75',
};

const styles = StyleSheet.create({
  box: { alignItems: 'center', gap: space.s },
  orb: { width: 88, height: 88, borderRadius: 44, alignItems: 'center', justifyContent: 'center' },
  core: { width: 34, height: 34, borderRadius: 17, backgroundColor: 'rgba(255,255,255,0.85)' },
  coreThinking: { width: 22, height: 22, borderRadius: 11 },
  label: { fontSize: 16, fontWeight: '600', textAlign: 'center', color: colors.text },
  mic: { minHeight: 48, minWidth: 120, paddingHorizontal: 16, borderRadius: 24, borderWidth: 1,
    borderColor: colors.secondary, alignItems: 'center', justifyContent: 'center' },
  micOff: { backgroundColor: colors.text, borderColor: colors.text },
  micText: { fontSize: 15, color: colors.text },
  micTextOff: { color: '#ffffff' },
  consent: { gap: space.s, alignItems: 'center' },
  consentText: { fontSize: 14, textAlign: 'center', color: colors.text },
  start: { minHeight: 56, paddingHorizontal: 24, borderRadius: 28, backgroundColor: colors.accent,
    alignItems: 'center', justifyContent: 'center' },
  startText: { color: '#ffffff', fontSize: 18, fontWeight: 'bold' },
});
