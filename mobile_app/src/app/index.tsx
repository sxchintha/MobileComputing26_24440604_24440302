import { useEffect, useState } from 'react';
import { Button, StyleSheet, Text, View } from 'react-native';

import { API_URL } from '../config';

const TIMEOUT_MS = 5000;

type Health = { state: 'checking' } | { state: 'ok' } | { state: 'failed'; reason: string };

const checkHealth = async (): Promise<Health> => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  try {
    const response = await fetch(`${API_URL}/health`, { signal: controller.signal });
    return response.ok ? { state: 'ok' } : { state: 'failed', reason: `HTTP ${response.status}` };
  } catch (error) {
    const reason = controller.signal.aborted ? `No reply in ${TIMEOUT_MS / 1000} s` : String(error);
    return { state: 'failed', reason };
  } finally {
    clearTimeout(timer);
  }
};

const HealthScreen = () => {
  const [health, setHealth] = useState<Health>({ state: 'checking' });

  useEffect(() => {
    checkHealth().then(setHealth);
  }, []);

  const checkAgain = () => {
    setHealth({ state: 'checking' });
    checkHealth().then(setHealth);
  };

  return (
    <View style={styles.container}>
      <Text style={styles.status}>
        {health.state === 'checking' && 'Checking backend…'}
        {health.state === 'ok' && 'Backend connected'}
        {health.state === 'failed' && 'Backend unreachable'}
      </Text>
      <Text style={styles.detail}>{API_URL}</Text>
      {health.state === 'failed' && <Text style={styles.detail}>{health.reason}</Text>}
      <Button title="Check again" onPress={checkAgain} disabled={health.state === 'checking'} />
    </View>
  );
};

export default HealthScreen;

const styles = StyleSheet.create({
  container: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    gap: 12,
    padding: 24,
  },
  status: {
    fontSize: 20,
    fontWeight: '600',
  },
  detail: {
    textAlign: 'center',
  },
});
