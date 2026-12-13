// Link: pair with the laptop (scan its QR code or paste the address), unpair, and read what
// the app keeps.

import { useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput } from 'react-native';

import { useLink, useLinkSnapshot } from '../link/LinkContext';
import { type PairingError, parsePairingUrl } from '../protocol/pairing';
import { homeView } from '../state/view';
import { BigButton, Card } from '../ui/Card';
import { colors, radius, space, tap, type } from '../ui/theme';
import { QrScanner } from './QrScanner';

const WHY_REFUSED: Record<PairingError, string> = {
  too_long: 'That text is too long to be a pairing address.',
  not_https: 'A pairing address must start with https://',
  bad_host: 'The address must be the IP address of the laptop, not a name.',
  bad_port: 'The address must include the port, for example :8444',
  bad_path: 'That is not a pairing address from the laptop.',
  bad_token: 'The pairing code at the end of the address is missing or incomplete.',
};

const STORED =
  'Nothing is saved on this phone. The pairing code, the laptop address and the last state ' +
  'are kept in memory only and are gone when the app closes. The camera is used only to read ' +
  'the QR code; no picture is kept or sent. This version collects no health data and talks ' +
  'only to the laptop you pair with.';

export function LinkScreen() {
  const link = useLink();
  const snapshot = useLinkSnapshot();
  const view = homeView(snapshot);
  const [text, setText] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const [scanning, setScanning] = useState(false);

  const paired = snapshot.status !== 'unpaired' && snapshot.status !== 'refused';

  function tryPair(candidate: string): void {
    const result = parsePairingUrl(candidate);
    setScanning(false);
    if (!result.ok) {
      setProblem(WHY_REFUSED[result.reason]);
      return;
    }
    setProblem(null);
    setText(''); // the pairing code does not stay in the text box
    link.pair(result.pairing);
  }

  return (
    <ScrollView style={styles.scroll} contentContainerStyle={styles.page} keyboardShouldPersistTaps="handled">
      <Text style={styles.status}>{view.connection}</Text>
      {view.hint !== null && <Text style={styles.problem}>{view.hint}</Text>}

      {paired ? (
        <BigButton title="Unpair" tone="plain" onPress={() => link.unpair()} />
      ) : scanning ? (
        <QrScanner onText={tryPair} onClose={() => setScanning(false)} />
      ) : (
        <>
          <Text style={styles.tip}>Put the phone and the laptop on the same Wi-Fi first.</Text>
          <BigButton title="Scan the QR code on the laptop" large onPress={() => setScanning(true)} />
          <Text style={styles.text}>Or paste the address printed under the QR code:</Text>
          <TextInput
            accessibilityLabel="Pairing address"
            value={text}
            onChangeText={setText}
            placeholder="https://192.168.1.20:8444/#…"
            autoCapitalize="none"
            autoCorrect={false}
            spellCheck={false}
            autoComplete="off"
            importantForAutofill="no"
            style={styles.input}
          />
          <BigButton title="Connect" onPress={() => tryPair(text)} />
        </>
      )}
      {problem !== null && <Text style={styles.problem}>{problem}</Text>}

      <Card style={styles.stored}>
        <Text accessibilityRole="header" style={styles.heading}>
          What this app stores
        </Text>
        <Text style={styles.text}>{STORED}</Text>
      </Card>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  scroll: { backgroundColor: colors.background },
  page: { padding: space.l, gap: space.m },
  status: { fontSize: type.bodyLarge, fontWeight: '600', color: colors.text },
  tip: { fontSize: type.body, color: colors.secondary },
  text: { fontSize: type.body, color: colors.text, lineHeight: 22 },
  input: {
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.card,
    borderRadius: radius.s,
    padding: space.m,
    minHeight: tap.min,
    fontSize: type.body,
    color: colors.text,
  },
  problem: { color: colors.danger, fontSize: type.body },
  stored: { marginTop: space.m },
  heading: { fontSize: type.body, fontWeight: 'bold', color: colors.text },
});
