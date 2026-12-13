// The SALUS voice in driving mode. It says one recorded line when the driving state changes and
// shows the words. During normal driving the driver may also talk to SALUS (TalkButton): that
// goes to the laptop's assistant, never to the DMS, and closes at the first sign of an alert.
// The alert works without any of this: vibration, the screen and the "I'm OK" button are
// separate. Settings live in memory only, like everything else on this phone.
// In an alert the driver may also answer by saying the code digit, if this build has an
// on-phone recogniser and the driver switched it on: nothing heard leaves the phone except the
// digit, and the laptop decides whether it counts (salus/hmi/server.py take_voice).

import { useEffect, useMemo, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { useLink, useLinkSnapshot } from '../link/LinkContext';
import { TALK_STATES, type FetchLike } from './assistant';
import { ARABIC } from './clips.generated';
import { answerFrom, type DigitListener } from './digits';
import { FRESH, lineText, nextCue, type TunisianScript, type VoiceLang, type VoiceMemory } from './lines';
import { createVoiceOut, type VoiceOut } from './player';
import { createSpeechListener } from './speechListener';
import { type Shown, TalkButton } from './TalkButton';

interface Props {
  voice?: VoiceOut; // tests pass a fake
  arabic?: Readonly<Record<string, string>>;
  fetchImpl?: FetchLike;
  listener?: DigitListener; // on-phone recogniser for the code digit; none in Expo Go
}

/** The prompt with the digit lasts at most 1.0 s; nothing heard before it ends + 150 ms counts. */
export const LISTEN_AFTER_MS = 1150;
export const LISTEN_MS = 2500;
const ASKING_STATES = new Set(['ALERT', 'VERIFICATION']);

type Said = { line: string; audible: boolean } | { shown: Shown };

export function VoiceAgent({ voice, arabic = ARABIC, fetchImpl, listener: given }: Props) {
  const link = useLink();
  const snapshot = useLinkSnapshot();
  const out = useMemo(() => voice ?? createVoiceOut(), [voice]);
  const listener = useMemo(() => given ?? createSpeechListener(), [given]);
  const memory = useRef<VoiceMemory>(FRESH);
  const [lang, setLang] = useState<VoiceLang>('tn'); // Tunisian first
  const [script, setScript] = useState<TunisianScript>('latin');
  const [muted, setMuted] = useState(false);
  const [said, setSaid] = useState<Said | null>(null);
  const [voiceAnswer, setVoiceAnswer] = useState(false); // off until the driver switches it on
  const settings = useRef({ lang, muted, voiceAnswer });
  settings.current = { lang, muted, voiceAnswer };
  const listenTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => out.release(), [out]);

  const stopListening = () => {
    if (listenTimer.current !== null) clearTimeout(listenTimer.current);
    listenTimer.current = null;
    listener.cancel();
  };
  useEffect(() => stopListening, [listener]); // eslint-disable-line react-hooks/exhaustive-deps

  /** Listen once for the digit of this challenge, after the prompt has finished playing. */
  const listenFor = (challengeId: number, now: VoiceLang) => {
    stopListening();
    listenTimer.current = setTimeout(() => {
      listenTimer.current = null;
      void listener.listen({ lang: now, ms: LISTEN_MS }).then((heard) => {
        const current = link.getSnapshot().dms;
        if (current === null || current.challengeId !== challengeId || !ASKING_STATES.has(current.state)) return;
        const digit = answerFrom(heard);
        if (heard !== null && heard.text !== '') setSaid({ shown: { words: digit === null ? 'Tap or steer.' : '…', heard: heard.text } });
        if (digit !== null) link.respondByVoice(digit);
      });
    }, LISTEN_AFTER_MS);
  };

  useEffect(() => {
    const { lang: now, muted: quiet, voiceAnswer: listening } = settings.current;
    const canAnswer = listener.available && listening;
    const result = nextCue(memory.current, snapshot, canAnswer ? snapshot.dms?.code ?? null : null);
    memory.current = result.memory;
    if (snapshot.status !== 'live' || snapshot.dms === null || !ASKING_STATES.has(snapshot.dms.state)) {
      stopListening(); // the alert is over (or the link is gone): never listen outside it
    }
    const cue = result.cue;
    if (cue === null) return;
    const audible = (!quiet || cue.urgent) && out.say(cue.line, now);
    if (cue.urgent && !audible) out.stop(); // never let an assistant reply run over an alert
    setSaid({ line: cue.line, audible });
    const challengeId = snapshot.dms?.challengeId ?? null;
    if (audible && challengeId !== null && /^L1[01]_[2-9]$/.test(cue.line)) listenFor(challengeId, now);
  }, [snapshot, out]); // eslint-disable-line react-hooks/exhaustive-deps

  const toggleVoiceAnswer = async () => {
    if (voiceAnswer) {
      stopListening();
      setVoiceAnswer(false);
      return;
    }
    const ok = listener.enable === undefined ? true : await listener.enable();
    if (ok) setVoiceAnswer(true);
    else setSaid({ shown: { words: 'Voice answer is not possible on this phone (no offline Arabic or French). Tap instead.' } });
  };

  const toggleMute = () => {
    if (!muted) out.stop();
    setMuted(!muted);
  };

  const talkOpen = snapshot.status === 'live' && snapshot.dms !== null
    && TALK_STATES.has(snapshot.dms.state);
  let words = 'SALUS';
  let note: string | null = null;
  let heard: string | undefined;
  if (said !== null && 'line' in said) {
    words = lineText(said.line, lang, script, arabic);
    if (!said.audible) note = muted ? 'Muted' : 'No recording for this line yet';
  } else if (said !== null) {
    const { shown } = said;
    words = shown.line !== undefined ? lineText(shown.line, lang, script, arabic) : shown.words;
    heard = shown.heard;
  }

  return (
    <View testID="voice-agent" style={styles.box}>
      {heard !== undefined && heard !== '' && (
        <Text style={styles.note} numberOfLines={2} testID="voice-heard">You: {heard}</Text>
      )}
      <Text style={styles.words} numberOfLines={3} testID="voice-words">{words}</Text>
      {note !== null && <Text style={styles.note}>{note}</Text>}
      <TalkButton
        open={talkOpen}
        endpoint={() => link.assistantEndpoint()}
        voice={out}
        lang={lang}
        muted={muted}
        onShow={(shown) => setSaid({ shown })}
        fetchImpl={fetchImpl}
      />
      <View style={styles.row}>
        <Chip label="تونسي" active={lang === 'tn'} onPress={() => setLang('tn')} />
        <Chip label="English" active={lang === 'en'} onPress={() => setLang('en')} />
        {lang === 'tn' && (
          <Chip
            label={script === 'latin' ? 'Latin' : 'عربي'}
            active={false}
            onPress={() => setScript(script === 'latin' ? 'arabic' : 'latin')}
            hint="Script for Tunisian words"
          />
        )}
        <Chip label={muted ? 'Sound off' : 'Sound on'} active={!muted} onPress={toggleMute}
          hint="Alerts and stop messages are always spoken" />
        {listener.available && (
          <Chip label={voiceAnswer ? 'Voice answer on' : 'Voice answer off'} active={voiceAnswer}
            onPress={() => void toggleVoiceAnswer()}
            hint="In an alert, say the digit SALUS asks for. Heard on this phone only." />
        )}
      </View>
    </View>
  );
}

function Chip({ label, active, onPress, hint }: {
  label: string; active: boolean; onPress: () => void; hint?: string;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ selected: active }}
      accessibilityHint={hint}
      onPress={onPress}
      style={[styles.chip, active && styles.chipOn]}
    >
      <Text style={[styles.chipText, active && styles.chipTextOn]}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  box: { minHeight: 96, gap: 6, padding: 8, borderWidth: 1, borderColor: '#888888', borderRadius: 8 },
  words: { fontSize: 18, textAlign: 'center' },
  note: { fontSize: 12, color: '#555555', textAlign: 'center' },
  row: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, justifyContent: 'center' },
  chip: { paddingVertical: 6, paddingHorizontal: 12, borderRadius: 16, borderWidth: 1, borderColor: '#555555' },
  chipOn: { backgroundColor: '#1f2937' },
  chipText: { fontSize: 14, color: '#1f2937' },
  chipTextOn: { color: '#ffffff' },
});
