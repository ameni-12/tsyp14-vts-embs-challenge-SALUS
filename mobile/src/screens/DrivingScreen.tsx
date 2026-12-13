// Driving mode: mirrors the DMS state, shows the alert and verification prompts with their
// countdown, sends "I'm OK", and shows the first-aid card once stopped.
// The phone cannot trigger, approve or cancel a stop; the only cancel is the wired console button.

import { useNavigation } from '@react-navigation/native';
import { useEffect } from 'react';
import { StyleSheet, Vibration, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { useLink, useLinkClock, useLinkSnapshot } from '../link/LinkContext';
import { driveView } from '../state/view';
import { BigButton } from '../ui/Card';
import { DrivePanel } from '../ui/DrivePanel';
import { colors, space } from '../ui/theme';
import { VoiceAgent } from '../voice/VoiceAgent';

const BUZZ = [0, 500, 200, 500, 200, 500, 800]; // repeats until answered or the alert ends

export function DrivingScreen() {
  const link = useLink();
  const snapshot = useLinkSnapshot();
  const navigation = useNavigation();
  const alerting = snapshot.status === 'live' && driveView(snapshot, 0).panel === 'alert';
  const view = driveView(snapshot, useLinkClock(alerting));

  // Buzz through the whole alert until answered, also when only braking or steering can cancel.
  const buzzing = view.panel === 'alert' && !view.responseSent;
  useEffect(() => {
    if (!buzzing) return undefined;
    Vibration.vibrate(BUZZ, true);
    return () => Vibration.cancel();
  }, [buzzing]);

  return (
    <SafeAreaView style={styles.page}>
      <DrivePanel view={view} onRespond={() => link.respond()} />

      {/* The SALUS voice: one recorded line per state change (Tunisian first), and hands-free
          talk with the laptop's assistant during normal driving. The alert works without it. */}
      <View testID="voice-agent-slot">
        <VoiceAgent />
      </View>

      <BigButton title="Exit driving mode" tone="plain" onPress={() => navigation.navigate('Home' as never)} />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  page: { flex: 1, padding: space.l, gap: space.m, backgroundColor: colors.background },
});
