import { CameraView, useCameraPermissions } from 'expo-camera';
import { StatusBar } from 'expo-status-bar';
import { useRef, useState } from 'react';
import { KeyboardAvoidingView, Platform, StyleSheet, Text, TextInput, View } from 'react-native';

import { colors, radius, type } from './theme';
import { Button } from './ui';

type Props = { example: string; title: string; hint: string; onCode: (code: string) => void };

const FRAME = 240;
const CORNER = 40;

// Scans a QR code with the camera, or takes the code typed in, because the emulator camera cannot easily show a QR.
const QrInput = ({ example, title, hint, onCode }: Props) => {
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
    <KeyboardAvoidingView style={styles.container} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      <StatusBar style="light" />
      <View style={styles.cameraArea}>
        <View style={styles.frame}>
          {permission?.granted ? (
            <CameraView
              style={StyleSheet.absoluteFill}
              facing="back"
              barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
              onBarcodeScanned={onScan}
            />
          ) : (
            <View style={styles.noCamera}>
              <Text style={styles.noCameraText}>The camera is needed to scan the QR code.</Text>
              <Button title="Allow camera" variant="secondary" onPress={requestPermission} />
            </View>
          )}
          <View style={styles.topLeft} />
          <View style={styles.topRight} />
          <View style={styles.bottomLeft} />
          <View style={styles.bottomRight} />
        </View>
        <View style={styles.caption}>
          <Text style={styles.title}>{title}</Text>
          <Text style={styles.hint}>{hint}</Text>
        </View>
      </View>

      <View style={styles.sheet}>
        <Text style={type.label} nativeID="codeLabel">
          Or type the code
        </Text>
        <View style={styles.manualRow}>
          <TextInput
            style={styles.input}
            accessibilityLabelledBy="codeLabel"
            placeholder={`e.g. ${example}`}
            placeholderTextColor={colors.muted}
            autoCapitalize="characters"
            autoCorrect={false}
            value={code}
            onChangeText={setCode}
            onSubmitEditing={() => code.trim() && onCode(code.trim())}
          />
          <View style={styles.next}>
            <Button title="Next" onPress={() => onCode(code.trim())} disabled={!code.trim()} />
          </View>
        </View>
      </View>
    </KeyboardAvoidingView>
  );
};

export default QrInput;

const corner = { position: 'absolute' as const, width: CORNER, height: CORNER, borderColor: colors.cameraFrame };

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: colors.camera },
  cameraArea: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 24, padding: 24 },
  frame: { width: FRAME, height: FRAME, borderRadius: 20, backgroundColor: '#1F2937', overflow: 'hidden' },
  noCamera: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 16 },
  noCameraText: { color: '#D1D5DB', textAlign: 'center', fontSize: 14 },
  topLeft: { ...corner, top: 0, left: 0, borderTopWidth: 4, borderLeftWidth: 4, borderTopLeftRadius: 20 },
  topRight: { ...corner, top: 0, right: 0, borderTopWidth: 4, borderRightWidth: 4, borderTopRightRadius: 20 },
  bottomLeft: { ...corner, bottom: 0, left: 0, borderBottomWidth: 4, borderLeftWidth: 4, borderBottomLeftRadius: 20 },
  bottomRight: { ...corner, bottom: 0, right: 0, borderBottomWidth: 4, borderRightWidth: 4, borderBottomRightRadius: 20 },
  caption: { alignItems: 'center', gap: 6 },
  title: { color: '#FFFFFF', fontSize: 18, fontWeight: '600', textAlign: 'center' },
  hint: { color: '#D1D5DB', fontSize: 15, lineHeight: 22, textAlign: 'center' },
  sheet: {
    backgroundColor: colors.background,
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    padding: 20,
    paddingBottom: 28,
    gap: 10,
  },
  manualRow: { flexDirection: 'row', gap: 8 },
  input: {
    flex: 1,
    height: 56,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.field,
    paddingHorizontal: 16,
    fontSize: 16,
    letterSpacing: 0.5,
    color: colors.ink,
  },
  next: { width: 96 },
});
