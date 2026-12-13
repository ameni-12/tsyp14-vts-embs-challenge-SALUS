// First-aid library: every card the car can show once stopped, readable at any time (for a
// bystander, or to read them before they are needed). Text from src/state/firstAid.ts.

import { ScrollView, StyleSheet, Text } from 'react-native';

import type { FirstAidKind } from '../protocol/messages';
import { FIRST_AID } from '../state/firstAid';
import { Card } from '../ui/Card';
import { FirstAidCardView } from '../ui/FirstAidCardView';
import { colors, space, type } from '../ui/theme';

type Medical = Exclude<FirstAidKind, 'C0_NORMAL'>;

/** The class code SALUS reports, as a short label above each card. */
export const AID_LABEL: Record<Medical, string> = {
  C1_CARDIAC: 'C1 · CARDIAC',
  C2_SEIZURE: 'C2 · SEIZURE',
  C3_UNCERTAIN: 'C3 · UNCERTAIN',
};

const KINDS = Object.keys(FIRST_AID) as Medical[];

export function FirstAidScreen() {
  return (
    <ScrollView style={styles.scroll} contentContainerStyle={styles.page}>
      <Card style={styles.emergency}>
        <Text accessibilityRole="header" style={styles.emergencyTitle}>
          Emergency in Tunisia: call 190 (SAMU)
        </Text>
        <Text style={styles.text}>
          When the car stops after an alert, the driving screen shows one of these cards, chosen from what
          SALUS measured. They are listed here so anyone can read them beforehand.
        </Text>
      </Card>
      {KINDS.map((kind) => (
        <FirstAidCardView key={kind} card={FIRST_AID[kind]} label={AID_LABEL[kind]} />
      ))}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  scroll: { backgroundColor: colors.background },
  page: { padding: space.l, gap: space.l },
  emergency: { backgroundColor: colors.dangerSoft },
  emergencyTitle: { fontSize: type.title, fontWeight: 'bold', color: colors.danger },
  text: { fontSize: type.body, color: colors.text, lineHeight: 22 },
});
