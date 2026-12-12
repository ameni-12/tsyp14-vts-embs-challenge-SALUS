// The round button in the middle of the bottom bar: enters driving mode.
// Drawn with plain views (a rim, a hub and three spokes); visual design comes later.

import type { BottomTabBarButtonProps } from '@react-navigation/bottom-tabs';
import { Pressable, StyleSheet, View } from 'react-native';

const SIZE = 64;
const RIM = 5;

export function WheelButton({ onPress }: BottomTabBarButtonProps) {
  return (
    <View style={styles.slot}>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel="Enter driving mode"
        onPress={onPress}
        style={styles.button}
      >
        <View style={styles.rim}>
          <View style={styles.spokeAcross} />
          <View style={styles.spokeDown} />
          <View style={styles.hub} />
        </View>
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  slot: { flex: 1, alignItems: 'center' },
  button: {
    width: SIZE,
    height: SIZE,
    borderRadius: SIZE / 2,
    marginTop: -SIZE / 3, // rises above the bar
    backgroundColor: '#1f2937',
    alignItems: 'center',
    justifyContent: 'center',
  },
  rim: {
    width: SIZE - 20,
    height: SIZE - 20,
    borderRadius: (SIZE - 20) / 2,
    borderWidth: RIM,
    borderColor: '#ffffff',
    alignItems: 'center',
    justifyContent: 'center',
  },
  spokeAcross: { position: 'absolute', left: 0, right: 0, height: RIM, backgroundColor: '#ffffff' },
  spokeDown: { position: 'absolute', top: '50%', bottom: 0, width: RIM, backgroundColor: '#ffffff' },
  hub: { width: 12, height: 12, borderRadius: 6, backgroundColor: '#ffffff' },
});
