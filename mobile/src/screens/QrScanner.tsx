// Reads the pairing QR code shown by the laptop. The camera picture is used on the phone to
// find the code and is never saved or sent; only the decoded text is handed on.

import { CameraView, useCameraPermissions } from 'expo-camera';
import { useRef } from 'react';
import { Button, StyleSheet, Text, View } from 'react-native';

export function QrScanner({ onText, onClose }: { onText: (text: string) => void; onClose: () => void }) {
  const [permission, requestPermission] = useCameraPermissions();
  const done = useRef(false);

  if (!permission?.granted) {
    return (
      <View style={styles.box}>
        <Text>The camera is needed once, to read the QR code on the laptop.</Text>
        <Button title="Allow the camera" onPress={() => void requestPermission()} />
        <Button title="Cancel" onPress={onClose} />
      </View>
    );
  }

  return (
    <View style={styles.box}>
      <CameraView
        style={styles.camera}
        facing="back"
        barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
        onBarcodeScanned={({ data }) => {
          if (done.current) return; // the camera reports the same code many times
          done.current = true;
          onText(data);
        }}
      />
      <Button title="Cancel" onPress={onClose} />
    </View>
  );
}

const styles = StyleSheet.create({
  box: { gap: 12 },
  camera: { height: 280 },
});
