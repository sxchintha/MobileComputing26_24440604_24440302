import { useLocalSearchParams, useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, Button, StyleSheet, Text, View } from 'react-native';

import { ApiError, describeError, getCurrentRide, getMe, NetworkError, park } from '../api';
import { useSession } from '../session';

// The lock command lives 30 s and the backend waits 5 s more for the bike's reply.
const WAIT_LIMIT_MS = 40_000;
const POLL_MS = 500;

type Phase =
  | { state: 'working' }
  | { state: 'ended'; chargedCents: number | null }
  | { state: 'failed'; message: string };

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

const formatMoney = (cents: number) => `Rs ${(cents / 100).toFixed(2)}`;

const EndingScreen = () => {
  const router = useRouter();
  const { token } = useSession();
  const { rideId, spot } = useLocalSearchParams<{ rideId: string; spot: string }>();
  const [phase, setPhase] = useState<Phase>({ state: 'working' });
  const [attempt, setAttempt] = useState(0);

  const run = useCallback(
    async (isCancelled: () => boolean) => {
      if (!token) return;
      const finish = (next: Phase) => {
        if (!isCancelled()) setPhase(next);
      };

      // The fare is only known to the backend, so the charge is read as the change in the wallet.
      const walletBefore = await getMe(token)
        .then((me) => me.wallet_cents)
        .catch(() => null);

      try {
        await park(token, Number(rideId), spot);
      } catch (e) {
        // On a network error the request may still have reached the backend, so the ride check below decides.
        if (!(e instanceof NetworkError)) {
          finish({ state: 'failed', message: describeError(e) });
          return;
        }
      }

      const startedAt = Date.now();
      while (!isCancelled() && Date.now() - startedAt < WAIT_LIMIT_MS) {
        try {
          // The ride stays open until the bike confirms that it locked.
          if ((await getCurrentRide(token)) === null) {
            const walletAfter = await getMe(token)
              .then((me) => me.wallet_cents)
              .catch(() => null);
            const charged = walletBefore !== null && walletAfter !== null ? walletBefore - walletAfter : null;
            finish({ state: 'ended', chargedCents: charged });
            return;
          }
        } catch (e) {
          if (!(e instanceof NetworkError)) {
            finish({ state: 'failed', message: describeError(e) });
            return;
          }
        }
        await sleep(POLL_MS);
      }
      finish({ state: 'failed', message: describeError(new ApiError(0, 'park_failed')) });
    },
    [token, rideId, spot],
  );

  useEffect(() => {
    let cancelled = false;
    run(() => cancelled);
    return () => {
      cancelled = true;
    };
  }, [run, attempt]);

  const retry = () => {
    setPhase({ state: 'working' });
    setAttempt((n) => n + 1);
  };

  return (
    <View style={styles.container}>
      {phase.state === 'working' && (
        <>
          <ActivityIndicator size="large" />
          <Text style={styles.title}>Locking the bike…</Text>
        </>
      )}
      {phase.state === 'ended' && (
        <>
          <Text style={styles.title}>Ride ended</Text>
          {phase.chargedCents !== null && <Text>Charged {formatMoney(phase.chargedCents)}</Text>}
          <Button title="Done" onPress={() => router.replace('/')} />
        </>
      )}
      {phase.state === 'failed' && (
        <>
          <Text style={styles.title}>Ride not ended</Text>
          <Text style={styles.message}>{phase.message}</Text>
          <Button title="Try again" onPress={retry} />
          <Button title="Use another spot" onPress={() => router.replace({ pathname: '/park', params: { rideId } })} />
          <Button title="Back to ride" color="#666" onPress={() => router.replace('/ride')} />
        </>
      )}
    </View>
  );
};

export default EndingScreen;

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 12, padding: 24 },
  title: { fontSize: 22, fontWeight: '600' },
  message: { textAlign: 'center' },
});
