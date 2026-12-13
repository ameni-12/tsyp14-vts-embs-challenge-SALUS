// Home: the link to the laptop, the last state the DMS reported, what SALUS watches, and quick
// ways in (pair, driving mode, guide, first aid, preview). Nothing shown here is saved.

import { useNavigation } from '@react-navigation/native';
import { useCallback, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';

import type { LinkStatus } from '../link/DmsLink';
import { useLinkSnapshot } from '../link/LinkContext';
import { guideSeen, markGuideSeen } from '../state/guide';
import { homeView } from '../state/view';
import { BigButton, Card, SectionTitle } from '../ui/Card';
import { colors, radius, space, type } from '../ui/theme';
import { GuideModal } from './GuideModal';
import { PreviewModal } from './PreviewModal';

const NOT_ON_LINK = 'Not sent by the laptop on this link';

const PILL: Record<LinkStatus, { text: string; color: string; soft: string }> = {
  unpaired: { text: 'OFF', color: colors.secondary, soft: colors.background },
  connecting: { text: 'CONNECTING', color: colors.warning, soft: colors.warningSoft },
  live: { text: 'LIVE', color: colors.ok, soft: colors.okSoft },
  lost: { text: 'LOST', color: colors.danger, soft: colors.dangerSoft },
  reconnecting: { text: 'LOST', color: colors.danger, soft: colors.dangerSoft },
  busy: { text: 'BUSY', color: colors.warning, soft: colors.warningSoft },
  refused: { text: 'REFUSED', color: colors.danger, soft: colors.dangerSoft },
};

const WATCHES: readonly { name: string; what: string }[] = [
  { name: 'Grip pulse', what: 'Pulse from the hands on the steering wheel.' },
  { name: 'Wheel motion', what: 'How the wheel moves: steady, jerky, or not at all.' },
  { name: 'Seat-belt ECG & breathing', what: 'Heart rhythm and breathing through the belt.' },
  { name: 'Driver camera', what: 'Eyes, head and posture of the driver.' },
  { name: 'Car controls', what: 'Braking and steering, which also cancel an alert.' },
];

function Row({ label, value }: { label: string; value: string }) {
  return (
    <View style={styles.row}>
      <Text style={styles.label}>{label}</Text>
      <Text style={styles.value}>{value}</Text>
    </View>
  );
}

export function HomeScreen() {
  const snapshot = useLinkSnapshot();
  const navigation = useNavigation();
  const view = homeView(snapshot);
  const state = view.stale ? `${view.state} (last report, not live)` : view.state;
  const pill = PILL[snapshot.status];
  const go = (screen: string) => navigation.navigate(screen as never);

  const [guideOpen, setGuideOpen] = useState(() => !guideSeen());
  const [previewOpen, setPreviewOpen] = useState(false);
  const closeGuide = useCallback(() => {
    markGuideSeen();
    setGuideOpen(false);
  }, []);
  const closePreview = useCallback(() => setPreviewOpen(false), []);

  return (
    <ScrollView style={styles.scroll} contentContainerStyle={styles.page}>
      <Card>
        <View style={styles.cardTop}>
          <Text accessibilityRole="header" style={styles.cardTitle}>
            Laptop link
          </Text>
          <Text
            accessibilityLabel={`Link status ${pill.text}`}
            style={[styles.pill, { color: pill.color, backgroundColor: pill.soft }]}
          >
            {pill.text}
          </Text>
        </View>
        <Row label="Connection" value={view.connection} />
        <Row label="DMS state" value={state} />
        {view.lostSensor !== null && <Row label="Sensor lost" value={view.lostSensor} />}
        {view.hint !== null && <Text style={styles.hint}>{view.hint}</Text>}
        {(snapshot.status === 'unpaired' || snapshot.status === 'refused') && (
          <BigButton title="Pair with the laptop" onPress={() => go('Link')} hint="Opens the Link tab" />
        )}
      </Card>

      <BigButton
        title="Open driving mode"
        large
        onPress={() => go('Drive')}
        hint="Full-screen mode for the dashboard"
      />

      <SectionTitle>Learn and try</SectionTitle>
      <View style={styles.grid}>
        <View style={styles.cell}>
          <BigButton title="How it works" tone="plain" onPress={() => setGuideOpen(true)} />
        </View>
        <View style={styles.cell}>
          <BigButton title="First-aid cards" tone="plain" onPress={() => go('FirstAid')} />
        </View>
      </View>
      <BigButton
        title="Preview the alert"
        tone="preview"
        onPress={() => setPreviewOpen(true)}
        hint="Plays a scripted alert on this phone only. Nothing is sent to the laptop."
      />

      <SectionTitle>What SALUS watches</SectionTitle>
      <Card>
        {WATCHES.map((item) => (
          <View key={item.name} style={styles.watch} accessible>
            <View style={styles.bullet} />
            <View style={styles.watchText}>
              <Text style={styles.watchName}>{item.name}</Text>
              <Text style={styles.watchWhat}>{item.what}</Text>
            </View>
          </View>
        ))}
      </Card>

      <SectionTitle>Readings on this phone</SectionTitle>
      <Card>
        <Row label="Heart rate" value={NOT_ON_LINK} />
        <Row label="Signal quality" value={NOT_ON_LINK} />
      </Card>

      <GuideModal visible={guideOpen} onClose={closeGuide} />
      <PreviewModal visible={previewOpen} onClose={closePreview} />
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  scroll: { backgroundColor: colors.background },
  page: { padding: space.l, gap: space.m, paddingBottom: space.xl * 2 },
  cardTop: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  cardTitle: { fontSize: type.title, fontWeight: 'bold', color: colors.text },
  pill: {
    fontSize: type.caption,
    fontWeight: '700',
    paddingHorizontal: space.s,
    paddingVertical: space.xs,
    borderRadius: radius.s,
    overflow: 'hidden',
  },
  row: { gap: 2, paddingVertical: space.xs },
  label: { fontSize: type.caption, color: colors.secondary },
  value: { fontSize: type.bodyLarge, color: colors.text },
  hint: { fontSize: type.body, color: colors.warning },
  grid: { flexDirection: 'row', gap: space.m },
  cell: { flex: 1 },
  watch: { flexDirection: 'row', gap: space.m, alignItems: 'flex-start', paddingVertical: space.xs },
  bullet: { width: 10, height: 10, borderRadius: 5, backgroundColor: colors.accent, marginTop: 6 },
  watchText: { flex: 1, gap: 2 },
  watchName: { fontSize: type.body, fontWeight: '600', color: colors.text },
  watchWhat: { fontSize: type.body, color: colors.secondary },
});
