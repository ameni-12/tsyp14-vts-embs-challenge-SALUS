// "Talk to SALUS" during normal driving. Tap to speak, tap again (or wait 8 s) to send.
// Off until the driver agrees that what they say goes to the laptop and, from there, to the
// speech and language services. The moment driving stops being normal (`open` false) any
// recording is thrown away, the turn in flight is abandoned and its answer is never played:
// the alert lines own the voice from then on.

import {
  RecordingPresets,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioRecorder,
} from 'expo-audio';
import { useEffect, useRef, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';

import { audioHeaders, type Endpoint, type FetchLike, MAX_RECORDING_MS, sendTurn, shownText } from './assistant';
import type { VoiceLang } from './lines';
import { type VoiceOut, voiceAudioMode } from './player';

type Phase = 'off' | 'consent' | 'ready' | 'recording' | 'thinking';

export interface Shown {
  words: string; // what SALUS says, or a status
  heard?: string; // what the laptop understood
  line?: string; // a recorded line was played instead (shown by the caller in the right script)
}

interface Props {
  open: boolean; // live link and normal driving
  endpoint: () => Endpoint | null;
  voice: VoiceOut;
  lang: VoiceLang;
  muted: boolean;
  onShow: (shown: Shown) => void;
  fetchImpl?: FetchLike; // tests pass a fake
}

const CONSENT = 'When you tap Talk, your voice is sent to this car\'s laptop, which uses Tapra '
  + '(speech) and Google Gemini (answers) over the internet. Nothing is kept after the answer. '
  + 'It works only during normal driving; alerts always use the recorded voice.';

export function TalkButton({ open, endpoint, voice, lang, muted, onShow, fetchImpl }: Props) {
  const recorder = useAudioRecorder(RecordingPresets.HIGH_QUALITY);
  const [phase, setPhase] = useState<Phase>('off');
  const generation = useRef(0); // changes whenever the assistant closes: late answers are dropped
  const abort = useRef<AbortController | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const phaseRef = useRef(phase);
  phaseRef.current = phase;
  const doFetch: FetchLike = fetchImpl ?? (fetch as unknown as FetchLike);

  const clearTimer = () => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  };

  const stopRecorder = async () => {
    clearTimer();
    try {
      await recorder.stop();
    } catch {
      // not recording
    }
    setAudioModeAsync(voiceAudioMode(false)).catch(() => undefined);
  };

  // Close at once when driving stops being normal.
  useEffect(() => {
    if (open) return;
    generation.current += 1;
    abort.current?.abort();
    abort.current = null;
    if (phaseRef.current === 'recording') void stopRecorder();
    if (phaseRef.current === 'recording' || phaseRef.current === 'thinking') setPhase('ready');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => () => {
    clearTimer();
    abort.current?.abort();
  }, []);

  const send = async () => {
    const mine = generation.current;
    await stopRecorder();
    const uri = recorder.uri;
    const target = endpoint();
    if (uri === null || target === null || mine !== generation.current) {
      setPhase('ready');
      return;
    }
    setPhase('thinking');
    onShow({ words: '…' });
    const controller = new AbortController();
    abort.current = controller;
    const answer = await sendTurn(target, uri, lang, doFetch, controller.signal);
    if (mine !== generation.current) return; // an alert began meanwhile: never play this
    abort.current = null;
    setPhase('ready');
    switch (answer.kind) {
      case 'say':
        if (answer.audioUrl === null) {
          onShow({ words: `${shownText(answer.say)} (voice unavailable, read only)`, heard: answer.heard });
          break;
        }
        if (!muted) voice.playUrl(answer.audioUrl, audioHeaders(target));
        onShow({ words: shownText(answer.say), heard: answer.heard });
        break;
      case 'line':
        if (!muted) voice.say(answer.line, lang);
        onShow({ words: '', heard: answer.heard, line: answer.line });
        break;
      case 'busy':
        onShow({ words: 'One moment, then try again.' });
        break;
      case 'refused':
        onShow({ words: 'The laptop refused this phone. Pair again.' });
        break;
      case 'unavailable':
        onShow({ words: 'The assistant is unavailable (no internet?). Alerts still work.' });
        break;
      case 'closed':
        break;
    }
  };

  const start = async () => {
    const permission = await requestRecordingPermissionsAsync().catch(() => ({ granted: false }));
    if (!permission.granted) {
      onShow({ words: 'Microphone not allowed. The assistant needs it; alerts do not.' });
      return;
    }
    if (!open) return;
    try {
      await setAudioModeAsync(voiceAudioMode(true));
      await recorder.prepareToRecordAsync();
      recorder.record();
    } catch {
      onShow({ words: 'Could not start the microphone.' });
      return;
    }
    voice.stop(); // stop SALUS talking while the driver talks
    setPhase('recording');
    timer.current = setTimeout(() => void send(), MAX_RECORDING_MS);
  };

  if (phase === 'off') {
    return <Small label="Assistant off" onPress={() => setPhase('consent')} />;
  }
  if (phase === 'consent') {
    return (
      <View style={styles.consent}>
        <Text style={styles.consentText}>{CONSENT}</Text>
        <View style={styles.row}>
          <Small label="I agree" onPress={() => setPhase('ready')} />
          <Small label="No" onPress={() => setPhase('off')} />
        </View>
      </View>
    );
  }
  if (!open) return null; // nothing to tap during an alert
  const label = phase === 'recording' ? 'Send' : phase === 'thinking' ? 'Thinking…' : 'Talk';
  return (
    <View style={styles.row}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={phase === 'recording' ? 'Send to SALUS' : 'Talk to SALUS'}
        disabled={phase === 'thinking'}
        onPress={() => void (phase === 'recording' ? send() : start())}
        style={[styles.talk, phase === 'recording' && styles.talkOn]}
      >
        <Text style={styles.talkText}>{label}</Text>
      </Pressable>
      <Small label="Assistant on" onPress={() => setPhase('off')} />
    </View>
  );
}

function Small({ label, onPress }: { label: string; onPress: () => void }) {
  return (
    <Pressable accessibilityRole="button" onPress={onPress} style={styles.small}>
      <Text style={styles.smallText}>{label}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, justifyContent: 'center', alignItems: 'center' },
  talk: { backgroundColor: '#1f2937', paddingVertical: 10, paddingHorizontal: 28, borderRadius: 24 },
  talkOn: { backgroundColor: '#b45309' },
  talkText: { color: '#ffffff', fontSize: 18, fontWeight: 'bold' },
  small: { paddingVertical: 6, paddingHorizontal: 12, borderRadius: 16, borderWidth: 1, borderColor: '#555555' },
  smallText: { fontSize: 14, color: '#1f2937' },
  consent: { gap: 6 },
  consentText: { fontSize: 13, textAlign: 'center' },
});
