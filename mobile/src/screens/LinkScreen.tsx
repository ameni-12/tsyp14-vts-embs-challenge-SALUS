// Link: pair with the laptop (scan its QR code or paste the address), unpair, and read what
// the app keeps.

import { useState } from 'react';
import { Button, ScrollView, StyleSheet, Text, TextInput } from 'react-native';

import { useLink, useLinkSnapshot } from '../link/LinkContext';
import { type PairingError, parsePairingUrl } from '../protocol/pairing';
import { homeView } from '../state/view';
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
    <ScrollView contentContainerStyle={styles.page} keyboardShouldPersistTaps="handled">
      <Text style={styles.status}>{view.connection}</Text>
      {view.hint !== null && <Text style={styles.problem}>{view.hint}</Text>}

      {paired ? (
        <Button title="Unpair" onPress={() => link.unpair()} />
      ) : scanning ? (
        <QrScanner onText={tryPair} onClose={() => setScanning(false)} />
      ) : (
        <>
          <Button title="Scan the QR code on the laptop" onPress={() => setScanning(true)} />
          <Text>Or paste the address printed under the QR code:</Text>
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
          <Button title="Connect" onPress={() => tryPair(text)} />
        </>
      )}
      {problem !== null && <Text style={styles.problem}>{problem}</Text>}

      <Text style={styles.heading}>What this app stores</Text>
      <Text>{STORED}</Text>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  page: { padding: 16, gap: 12 },
  status: { fontSize: 18 },
  input: { borderWidth: 1, borderColor: '#888888', padding: 8, fontSize: 16 },
  problem: { color: '#b91c1c', fontSize: 15 },
  heading: { fontSize: 16, fontWeight: 'bold', marginTop: 12 },
});
