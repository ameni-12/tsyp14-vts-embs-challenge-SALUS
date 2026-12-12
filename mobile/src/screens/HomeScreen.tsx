// Home: what the DMS on the laptop reports right now. Nothing shown here is saved.

import { useNavigation } from '@react-navigation/native';
import { Button, ScrollView, StyleSheet, Text, View } from 'react-native';

import { useLinkSnapshot } from '../link/LinkContext';
import { homeView } from '../state/view';

const NOT_ON_LINK = 'Not sent by the laptop on this link';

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

  return (
    <ScrollView contentContainerStyle={styles.page}>
      <Row label="Connection" value={view.connection} />
      <Row label="DMS state" value={state} />
      {view.lostSensor !== null && <Row label="Sensor lost" value={view.lostSensor} />}
      <Row label="Heart rate" value={NOT_ON_LINK} />
      <Row label="Signal quality" value={NOT_ON_LINK} />
      {view.hint !== null && <Text style={styles.hint}>{view.hint}</Text>}
      {snapshot.status === 'unpaired' && (
        <Button title="Pair with the laptop" onPress={() => navigation.navigate('Link' as never)} />
      )}
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  page: { padding: 16, gap: 12 },
  row: { gap: 2 },
  label: { fontSize: 13, color: '#555555' },
  value: { fontSize: 18 },
  hint: { fontSize: 15, color: '#9a3412' },
});
