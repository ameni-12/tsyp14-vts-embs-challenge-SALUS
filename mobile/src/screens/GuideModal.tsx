// "How it works": the first-run guide, a few cards with Back / Next. Shown on the first start of
// the app (remembered in memory only) and re-opened from Home.

import { useState } from 'react';
import { Modal, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { GUIDE } from '../state/guide';
import { BigButton } from '../ui/Card';
import { colors, radius, space, tap, type } from '../ui/theme';
import { useCloseOnRealAlert } from '../ui/useCloseOnRealAlert';

export function GuideModal({ visible, onClose }: { visible: boolean; onClose: () => void }) {
  const [index, setIndex] = useState(0);
  useCloseOnRealAlert(visible, onClose);

  const close = () => {
    setIndex(0);
    onClose();
  };
  const card = GUIDE[index];
  const last = index === GUIDE.length - 1;

  return (
    <Modal visible={visible} animationType="slide" presentationStyle="pageSheet" onRequestClose={close}>
      <SafeAreaView style={styles.page}>
        <View style={styles.top}>
          <Text style={styles.progress} accessibilityLabel={`Step ${index + 1} of ${GUIDE.length}`}>
            {index + 1} / {GUIDE.length}
          </Text>
          {!last && (
            <Pressable accessibilityRole="button" accessibilityLabel="Skip the guide" onPress={close} style={styles.skip}>
              <Text style={styles.skipText}>Skip</Text>
            </Pressable>
          )}
        </View>

        <View style={styles.dots} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
          {GUIDE.map((item, at) => (
            <View key={item.key} style={[styles.dot, at === index && styles.dotOn]} />
          ))}
        </View>

        <ScrollView contentContainerStyle={styles.body}>
          <Text accessibilityRole="header" style={styles.title}>
            {card.title}
          </Text>
          {card.body.map((line) => (
            <Text key={line} style={styles.line}>
              {line}
            </Text>
          ))}
        </ScrollView>

        <View style={styles.actions}>
          {index > 0 && (
            <View style={styles.action}>
              <BigButton title="Back" tone="plain" onPress={() => setIndex(index - 1)} />
            </View>
          )}
          <View style={styles.action}>
            <BigButton
              title={last ? 'Start using SALUS' : 'Next'}
              onPress={() => (last ? close() : setIndex(index + 1))}
            />
          </View>
        </View>
      </SafeAreaView>
    </Modal>
  );
}

const styles = StyleSheet.create({
  page: { flex: 1, backgroundColor: colors.background, padding: space.xl, gap: space.l },
  top: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', minHeight: tap.min },
  progress: { fontSize: type.body, color: colors.secondary, fontVariant: ['tabular-nums'] },
  skip: { minHeight: tap.min, minWidth: tap.min, alignItems: 'flex-end', justifyContent: 'center' },
  skipText: { fontSize: type.bodyLarge, color: colors.accent, fontWeight: '600' },
  dots: { flexDirection: 'row', gap: space.s },
  dot: { flex: 1, height: 4, borderRadius: 2, backgroundColor: colors.border },
  dotOn: { backgroundColor: colors.accent },
  body: { gap: space.l, paddingTop: space.l },
  title: { fontSize: type.hero, fontWeight: 'bold', color: colors.text },
  line: {
    fontSize: type.bodyLarge,
    lineHeight: 26,
    color: colors.text,
    backgroundColor: colors.card,
    borderRadius: radius.m,
    padding: space.l,
    overflow: 'hidden',
  },
  actions: { flexDirection: 'row', gap: space.m },
  action: { flex: 1 },
});
