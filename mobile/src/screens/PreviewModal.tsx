// "Preview the alert": plays the scripted timeline of src/state/preview.ts through the same
// driving-screen rendering, on this phone only. It never uses the link to the laptop: "I'm OK"
// here only changes the local script. A real alert closes the preview at once.

import { useCallback, useEffect, useState } from 'react';
import { Modal, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { type PreviewAnswer, previewAt, previewChallenge } from '../state/preview';
import { driveView } from '../state/view';
import { BigButton } from '../ui/Card';
import { DrivePanel } from '../ui/DrivePanel';
import { colors, radius, space, type } from '../ui/theme';
import { useCloseOnRealAlert } from '../ui/useCloseOnRealAlert';

export const PREVIEW_TICK_MS = 100;

export function PreviewModal({ visible, onClose }: { visible: boolean; onClose: () => void }) {
  const [elapsed, setElapsed] = useState(0);
  const [answer, setAnswer] = useState<PreviewAnswer | null>(null);
  const frame = previewAt(elapsed, answer);
  const running = visible && frame.outcome === 'running';

  const restart = useCallback(() => {
    setElapsed(0);
    setAnswer(null);
  }, []);
  const close = useCallback(() => {
    restart();
    onClose();
  }, [restart, onClose]);
  useCloseOnRealAlert(visible, close);

  useEffect(() => {
    if (!running) return undefined;
    const timer = setInterval(() => setElapsed((value) => value + PREVIEW_TICK_MS), PREVIEW_TICK_MS);
    return () => clearInterval(timer);
  }, [running]);

  const respond = () => {
    const challengeId = previewChallenge(elapsed, answer);
    if (challengeId !== null) setAnswer({ challengeId, at: elapsed });
  };

  return (
    <Modal visible={visible} animationType="slide" presentationStyle="fullScreen" onRequestClose={close}>
      <SafeAreaView style={styles.page}>
        <View style={styles.banner} accessibilityRole="summary">
          <Text style={styles.bannerTitle}>PREVIEW — not connected</Text>
          <Text style={styles.bannerText}>A scripted alert on this phone only. Nothing is sent to the laptop.</Text>
        </View>
        <Text style={styles.note} accessibilityLiveRegion="polite">
          {frame.note}
        </Text>

        <DrivePanel
          view={driveView(frame.snapshot, elapsed)}
          onRespond={respond}
          answeredText="Answer noted (preview: nothing sent)"
        />

        <View style={styles.actions}>
          {frame.outcome !== 'running' && (
            <View style={styles.action}>
              <BigButton title="Replay" tone="preview" onPress={restart} />
            </View>
          )}
          <View style={styles.action}>
            <BigButton title="Close preview" tone="plain" onPress={close} />
          </View>
        </View>
      </SafeAreaView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  page: { flex: 1, padding: space.l, gap: space.m, backgroundColor: colors.background },
  banner: { backgroundColor: colors.preview, borderRadius: radius.s, padding: space.m, gap: 2 },
  bannerTitle: { color: colors.onColor, fontSize: type.bodyLarge, fontWeight: 'bold', letterSpacing: 0.5 },
  bannerText: { color: colors.onColor, fontSize: type.caption },
  note: {
    fontSize: type.body,
    color: colors.preview,
    backgroundColor: colors.previewSoft,
    borderRadius: radius.s,
    padding: space.m,
    overflow: 'hidden',
  },
  actions: { flexDirection: 'row', gap: space.m },
  action: { flex: 1 },
});
