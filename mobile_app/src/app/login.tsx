import { useState } from 'react';
import { KeyboardAvoidingView, Platform, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { describeError, login } from '../api';
import { useSession } from '../session';
import { colors, radius, type } from '../theme';
import { Banner, Button } from '../ui';

const LoginScreen = () => {
  const { signIn } = useSession();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      await signIn(await login(email.trim(), password));
    } catch (e) {
      setError(describeError(e));
      setBusy(false);
    }
  };

  return (
    <SafeAreaView style={styles.flex}>
    <KeyboardAvoidingView style={styles.flex} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
      <ScrollView contentContainerStyle={styles.container} keyboardShouldPersistTaps="handled">
        <View style={styles.brand}>
          <View style={styles.logo}>
            <Text style={styles.logoText}>B</Text>
          </View>
          <Text style={styles.brandName}>Bike Share</Text>
        </View>

        <View style={styles.intro}>
          <Text style={styles.headline}>Ride across the city.</Text>
          <Text style={type.body}>Scan a bike, ride, and park at any spot inside the service area.</Text>
        </View>

        <View style={styles.form}>
          <View style={styles.field}>
            <Text style={type.label} nativeID="emailLabel">
              Email
            </Text>
            <TextInput
              style={styles.input}
              accessibilityLabelledBy="emailLabel"
              placeholder="you@example.com"
              placeholderTextColor={colors.muted}
              autoCapitalize="none"
              autoCorrect={false}
              keyboardType="email-address"
              value={email}
              onChangeText={setEmail}
            />
          </View>
          <View style={styles.field}>
            <Text style={type.label} nativeID="passwordLabel">
              Password
            </Text>
            <TextInput
              style={styles.input}
              accessibilityLabelledBy="passwordLabel"
              placeholder="Password"
              placeholderTextColor={colors.muted}
              secureTextEntry
              value={password}
              onChangeText={setPassword}
              onSubmitEditing={submit}
            />
          </View>
          {error && <Banner tone="danger">{error}</Banner>}
        </View>

        <View style={styles.actions}>
          <Button title="Sign in" onPress={submit} disabled={!email || !password} busy={busy} />
        </View>
      </ScrollView>
    </KeyboardAvoidingView>
    </SafeAreaView>
  );
};

export default LoginScreen;

const styles = StyleSheet.create({
  flex: { flex: 1, backgroundColor: colors.background },
  container: { flexGrow: 1, padding: 24, paddingTop: 32, gap: 32 },
  brand: { flexDirection: 'row', alignItems: 'center', gap: 10 },
  logo: { width: 40, height: 40, borderRadius: 12, backgroundColor: colors.primary, alignItems: 'center', justifyContent: 'center' },
  logoText: { color: '#FFFFFF', fontSize: 20, fontWeight: '700' },
  brandName: { fontSize: 20, fontWeight: '700', color: colors.ink },
  intro: { gap: 10 },
  headline: { fontSize: 32, lineHeight: 38, fontWeight: '700', color: colors.ink },
  form: { gap: 16 },
  field: { gap: 6 },
  input: {
    height: 52,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: radius.field,
    paddingHorizontal: 16,
    fontSize: 16,
    color: colors.ink,
  },
  actions: { marginTop: 'auto' },
});
