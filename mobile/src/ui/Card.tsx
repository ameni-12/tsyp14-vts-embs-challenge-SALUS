// Small shared building blocks: a white rounded card, a section heading and a large button.

import type { ReactNode } from 'react';
import { Pressable, StyleSheet, Text, View, type ViewStyle } from 'react-native';

import { colors, radius, space, tap, type } from './theme';

export function Card({ children, style }: { children: ReactNode; style?: ViewStyle }) {
  return <View style={[styles.card, style]}>{children}</View>;
}

export function SectionTitle({ children }: { children: string }) {
  return (
    <Text accessibilityRole="header" style={styles.section}>
      {children}
    </Text>
  );
}

type Tone = 'accent' | 'ok' | 'danger' | 'preview' | 'plain';

const FILL: Record<Tone, string> = {
  accent: colors.accent,
  ok: colors.ok,
  danger: colors.danger,
  preview: colors.preview,
  plain: colors.card,
};

export function BigButton({
  title,
  onPress,
  tone = 'accent',
  hint,
  large = false,
}: {
  title: string;
  onPress: () => void;
  tone?: Tone;
  hint?: string;
  large?: boolean;
}) {
  const plain = tone === 'plain';
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={title}
      accessibilityHint={hint}
      onPress={onPress}
      style={({ pressed }) => [
        styles.button,
        { backgroundColor: FILL[tone], minHeight: large ? tap.driving : tap.min },
        plain && styles.plainButton,
        pressed && styles.pressed,
      ]}
    >
      <Text style={[styles.buttonText, plain && styles.plainText]}>{title}</Text>
    </Pressable>
  );
}

const styles = StyleSheet.create({
  card: {
    backgroundColor: colors.card,
    borderRadius: radius.m,
    padding: space.l,
    gap: space.s,
  },
  section: {
    fontSize: type.caption,
    fontWeight: '600',
    color: colors.secondary,
    textTransform: 'uppercase',
    letterSpacing: 0.5,
    marginTop: space.m,
    marginHorizontal: space.xs,
  },
  button: {
    borderRadius: radius.m,
    paddingHorizontal: space.l,
    alignItems: 'center',
    justifyContent: 'center',
  },
  plainButton: { borderWidth: 1, borderColor: colors.border },
  pressed: { opacity: 0.75 },
  buttonText: { color: colors.onColor, fontSize: type.bodyLarge, fontWeight: '600', textAlign: 'center' },
  plainText: { color: colors.accent },
});
