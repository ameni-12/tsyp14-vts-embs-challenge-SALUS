// One first-aid card (title, numbered steps, source line). The text comes from
// src/state/firstAid.ts only; this file only lays it out.

import { StyleSheet, Text, View } from 'react-native';

import { AID_SOURCE, type FirstAidCard } from '../state/firstAid';
import { colors, radius, space, type } from './theme';

export function FirstAidCardView({ card, label }: { card: FirstAidCard; label?: string }) {
  return (
    <View style={styles.card}>
      {label !== undefined && <Text style={styles.label}>{label}</Text>}
      <Text accessibilityRole="header" style={styles.title}>
        {card.title}
      </Text>
      {card.steps.map((step, index) => (
        <View key={step} style={styles.stepRow}>
          <Text style={styles.number}>{index + 1}</Text>
          <Text style={styles.step}>{step}</Text>
        </View>
      ))}
      <Text style={styles.source}>{AID_SOURCE}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    alignSelf: 'stretch',
    gap: space.m,
    backgroundColor: colors.card,
    borderRadius: radius.m,
    borderLeftWidth: 6,
    borderLeftColor: colors.danger,
    padding: space.l,
  },
  label: { fontSize: type.caption, fontWeight: '700', color: colors.danger, letterSpacing: 0.5 },
  title: { fontSize: type.title, fontWeight: 'bold', color: colors.text },
  stepRow: { flexDirection: 'row', gap: space.m, alignItems: 'flex-start' },
  number: {
    width: 28,
    height: 28,
    borderRadius: 14,
    backgroundColor: colors.dangerSoft,
    color: colors.danger,
    fontWeight: 'bold',
    fontSize: type.body,
    textAlign: 'center',
    lineHeight: 28,
    overflow: 'hidden',
  },
  step: { flex: 1, fontSize: type.bodyLarge, color: colors.text, lineHeight: 25 },
  source: { fontSize: type.caption, color: colors.secondary },
});
