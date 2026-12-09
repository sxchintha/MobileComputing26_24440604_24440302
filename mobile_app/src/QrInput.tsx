import { CameraView, useCameraPermissions } from 'expo-camera';
import { useRef, useState } from 'react';
import { Button, StyleSheet, Text, TextInput, View } from 'react-native';

type Props = { example: string; onCode: (code: string) => void };

// Scans a QR code with the camera, or takes the code typed in, because the emulator camera cannot easily show a QR.
const QrInput = ({ example, onCode }: Props) => {
  const [permission, requestPermission] = useCameraPermissions();
  const [code, setCode] = useState('');
  const scanned = useRef(false);

  const onScan = ({ data }: { data: string }) => {
    // The camera reports the same code many times per second; only the first one counts.
    if (scanned.current) return;
    scanned.current = true;
    onCode(data);
  };

  return (
    <View style={styles.container}>
      {permission?.granted ? (
        <CameraView
          style={styles.camera}
          facing="back"
          barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
          onBarcodeScanned={onScan}
        />
      ) : (
        <View style={styles.camera}>
          <Text style={styles.hint}>The camera is needed to scan the QR code.</Text>
          <Button title="Allow camera" onPress={requestPermission} />
        </View>
      )}
      <View style={styles.manual}>
        <Text style={styles.hint}>Or type the code (for example {example})</Text>
        <TextInput
          style={styles.input}
          placeholder="Code"
          autoCapitalize="characters"
          autoCorrect={false}
          value={code}
          onChangeText={setCode}
          onSubmitEditing={() => code.trim() && onCode(code.trim())}
        />
        <Button title="Continue" onPress={() => onCode(code.trim())} disabled={!code.trim()} />
      </View>
    </View>
  );
};

export default QrInput;

const styles = StyleSheet.create({
  container: { flex: 1 },
  camera: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 24 },
  manual: { gap: 10, padding: 24 },
  hint: { textAlign: 'center' },
  input: { borderWidth: 1, borderColor: '#999', borderRadius: 6, padding: 10, fontSize: 16 },
});
