// What driving mode shows for a DriveView: banner, title, countdown, the "I'm OK" button and
// the first-aid card. Presentational only: the live screen and the offline preview both use it,
// and each decides what pressing "I'm OK" does.

import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';

import type { DriveView } from '../state/view';
import { FirstAidCardView } from './FirstAidCardView';
import { colors, radius, space, type } from './theme';

const TONE: Record<DriveView['panel'], string> = {
  unpaired: colors.secondary,
  waiting: colors.secondary,
  stale: colors.warning,
  monitor: colors.ok,
  alert: colors.danger,
  stopping: colors.danger,
  stopped: colors.danger,
};

interface Props {
  view: DriveView;
  onRespond: () => void;
  answeredText?: string;
}

export function DrivePanel({ view, onRespond, answeredText = 'Answer sent to the laptop' }: Props) {
  const tone = TONE[view.panel];
  return (
    <>
      {view.banner !== null && (
        <Text accessibilityRole="alert" style={styles.banner}>
          {view.banner}
        </Text>
      )}

      <ScrollView contentContainerStyle={styles.main}>
        <View style={[styles.dot, { backgroundColor: tone }]} />
        <Text accessibilityRole="header" style={[styles.title, { color: view.panel === 'monitor' ? colors.text : tone }]}>
          {view.title}
        </Text>
        {view.detail !== null && <Text style={styles.detail}>{view.detail}</Text>}
        {view.countdownMs !== null && (
          <Text accessibilityLabel={`${(view.countdownMs / 1000).toFixed(1)} seconds left`} style={styles.countdown}>
            {(view.countdownMs / 1000).toFixed(1)} s
          </Text>
        )}
        {view.canRespond && (
          <Pressable
            accessibilityRole="button"
            accessibilityLabel="I'm OK"
            onPress={onRespond}
            style={({ pressed }) => [styles.ok, pressed && styles.pressed]}
          >
            <Text style={styles.okText}>I'M OK</Text>
          </Pressable>
        )}
        {view.responseSent && <Text style={styles.sent}>{answeredText}</Text>}
        {view.firstAid !== null && <FirstAidCardView card={view.firstAid} />}
      </ScrollView>
    </>
  );
}

const styles = StyleSheet.create({
  banner: {
    backgroundColor: colors.danger,
    color: colors.onColor,
    fontSize: type.bodyLarge,
    fontWeight: 'bold',
    padding: space.m,
    borderRadius: radius.s,
  },
  main: { flexGrow: 1, alignItems: 'center', justifyContent: 'center', gap: space.l, paddingVertical: space.l },
  dot: { width: 14, height: 14, borderRadius: 7 },
  title: { fontSize: type.hero, fontWeight: 'bold', textAlign: 'center' },
  detail: { fontSize: type.bodyLarge, textAlign: 'center', color: colors.text },
  countdown: { fontSize: 56, fontWeight: 'bold', color: colors.text, fontVariant: ['tabular-nums'] },
  ok: {
    backgroundColor: colors.ok,
    paddingVertical: 32,
    paddingHorizontal: 48,
    borderRadius: radius.l,
    minWidth: 240,
    alignItems: 'center',
  },
  pressed: { opacity: 0.8 },
  okText: { color: colors.onColor, fontSize: 40, fontWeight: 'bold' },
  sent: { fontSize: type.bodyLarge, textAlign: 'center', color: colors.ok, fontWeight: '600' },
});
