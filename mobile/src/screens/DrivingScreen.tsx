// Driving mode: mirrors the DMS state, shows the alert and verification prompts with their
// countdown, sends "I'm OK", and shows the first-aid card once stopped.
// The phone cannot trigger, approve or cancel a stop; the only cancel is the wired console button.

import { useNavigation } from '@react-navigation/native';
import { useEffect } from 'react';
import { Button, Pressable, ScrollView, StyleSheet, Text, Vibration, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { useLink, useLinkClock, useLinkSnapshot } from '../link/LinkContext';
import { AID_SOURCE } from '../state/firstAid';
import { driveView } from '../state/view';

const BUZZ = [0, 500, 200, 500, 200, 500, 800]; // repeats until answered or the alert ends

export function DrivingScreen() {
  const link = useLink();
  const snapshot = useLinkSnapshot();
  const navigation = useNavigation();
  const alerting = snapshot.status === 'live' && driveView(snapshot, 0).panel === 'alert';
  const view = driveView(snapshot, useLinkClock(alerting));

  const buzzing = view.canRespond;
  useEffect(() => {
    if (!buzzing) return undefined;
    Vibration.vibrate(BUZZ, true);
    return () => Vibration.cancel();
  }, [buzzing]);

  return (
    <SafeAreaView style={styles.page}>
      {view.banner !== null && <Text style={styles.banner}>{view.banner}</Text>}

      <ScrollView contentContainerStyle={styles.main}>
        <Text style={styles.title}>{view.title}</Text>
        {view.detail !== null && <Text style={styles.detail}>{view.detail}</Text>}
        {view.countdownMs !== null && (
          <Text style={styles.countdown}>{(view.countdownMs / 1000).toFixed(1)} s</Text>
        )}
        {view.canRespond && (
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="I'm OK"
            onPress={() => link.respond()}
            style={styles.ok}
          >
            <Text style={styles.okText}>I'M OK</Text>
          </Pressable>
        )}
        {view.responseSent && <Text style={styles.detail}>Answer sent to the laptop</Text>}
        {view.firstAid !== null && (
          <View style={styles.card}>
            <Text style={styles.cardTitle}>{view.firstAid.title}</Text>
            {view.firstAid.steps.map((step, index) => (
              <Text key={step} style={styles.step}>
                {index + 1}. {step}
              </Text>
            ))}
            <Text style={styles.source}>{AID_SOURCE}</Text>
          </View>
        )}
      </ScrollView>

      {/* ==================== VOICE AGENT SLOT ====================
          Reserved for the voice agent (English or Tunisian Arabic). Nothing is built here yet:
          no microphone, no speech, no network. Replace this one View when the agent is added. */}
      <View testID="voice-agent-slot" style={styles.voiceSlot}>
        <Text style={styles.voiceText}>Voice agent area (not built yet)</Text>
      </View>
      {/* ================== END OF VOICE AGENT SLOT ================== */}

      <Button title="Exit driving mode" onPress={() => navigation.navigate('Home' as never)} />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  page: { flex: 1, padding: 16, gap: 12 },
  banner: { backgroundColor: '#b91c1c', color: '#ffffff', fontSize: 18, fontWeight: 'bold', padding: 12 },
  main: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', gap: 16 },
  title: { fontSize: 32, fontWeight: 'bold', textAlign: 'center' },
  detail: { fontSize: 18, textAlign: 'center' },
  countdown: { fontSize: 48, fontWeight: 'bold' },
  ok: { backgroundColor: '#15803d', paddingVertical: 32, paddingHorizontal: 48, borderRadius: 16 },
  okText: { color: '#ffffff', fontSize: 40, fontWeight: 'bold' },
  card: { alignSelf: 'stretch', gap: 8 },
  cardTitle: { fontSize: 22, fontWeight: 'bold' },
  step: { fontSize: 18 },
  source: { fontSize: 12, color: '#555555' },
  voiceSlot: {
    height: 96,
    borderWidth: 2,
    borderStyle: 'dashed',
    borderColor: '#888888',
    alignItems: 'center',
    justifyContent: 'center',
  },
  voiceText: { color: '#555555' },
});
