import { useLocalSearchParams, useRouter } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Button, StyleSheet, Text, View } from 'react-native';

import { ApiError, describeError, getCurrentRide, NetworkError, unlock } from '../api';
import { useSession } from '../session';

// The command lives 30 s and the backend waits 5 s more for the bike's reply.
const WAIT_LIMIT_MS = 40_000;
// Short, because the poll interval is added to the measured time from scan to unlocked.
const POLL_MS = 200;

type Phase = { state: 'working' } | { state: 'unlocked'; ms: number } | { state: 'failed'; message: string };

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

const UnlockScreen = () => {
  const router = useRouter();
  const { token } = useSession();
  // With no code, the screen only waits for an unlock that is already under way.
  const { qr } = useLocalSearchParams<{ qr?: string }>();
  const [phase, setPhase] = useState<Phase>({ state: 'working' });
  const [attempt, setAttempt] = useState(0);
  const startedAt = useRef(0);

  const run = useCallback(
    async (isCancelled: () => boolean) => {
      if (!token) return;
      startedAt.current = Date.now();
      const finish = (next: Phase) => {
        if (!isCancelled()) setPhase(next);
      };

      if (qr) {
        try {
          await unlock(token, qr);
        } catch (e) {
          // A retry after a lost reply finds the ride already open: keep waiting for it, never unlock twice.
          const alreadyOpen = e instanceof ApiError && e.code === 'ride_already_open';
          // On a network error the request may still have reached the backend, so the ride check below decides.
          if (!alreadyOpen && !(e instanceof NetworkError)) {
            finish({ state: 'failed', message: describeError(e) });
            return;
          }
        }
      }

      while (!isCancelled() && Date.now() - startedAt.current < WAIT_LIMIT_MS) {
        try {
          const ride = await getCurrentRide(token);
          if (ride?.status === 'active') {
            const ms = Date.now() - startedAt.current;
            console.log(`unlock_latency_ms=${ms}`);
            finish({ state: 'unlocked', ms });
            return;
          }
          if (!ride) break;
        } catch (e) {
          if (!(e instanceof NetworkError)) {
            finish({ state: 'failed', message: describeError(e) });
            return;
          }
        }
        await sleep(POLL_MS);
      }
      finish({ state: 'failed', message: describeError(new ApiError(0, 'unlock_failed')) });
    },
    [token, qr],
  );

  const retry = () => {
    setPhase({ state: 'working' });
    setAttempt((n) => n + 1);
  };

  useEffect(() => {
    let cancelled = false;
    run(() => cancelled);
    return () => {
      cancelled = true;
    };
  }, [run, attempt]);

  return (
    <View style={styles.container}>
      {phase.state === 'working' && (
        <>
          <ActivityIndicator size="large" />
          <Text style={styles.title}>Unlocking…</Text>
        </>
      )}
      {phase.state === 'unlocked' && (
        <>
          <Text style={styles.title}>Unlocked</Text>
          <Text>{(phase.ms / 1000).toFixed(2)} s from scan</Text>
        </>
      )}
      {phase.state === 'failed' && (
        <>
          <Text style={styles.title}>Not unlocked</Text>
          <Text style={styles.message}>{phase.message}</Text>
          <Button title="Try again" onPress={retry} />
        </>
      )}
      {phase.state === 'unlocked' && <Button title="Go to ride" onPress={() => router.replace('/ride')} />}
      {phase.state === 'failed' && <Button title="Back" color="#666" onPress={() => router.replace('/')} />}
    </View>
  );
};

export default UnlockScreen;

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 24 },
  title: { fontSize: 22, fontWeight: '600' },
  message: { textAlign: 'center' },
});
