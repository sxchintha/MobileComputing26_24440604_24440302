import { useLocalSearchParams, useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ActivityIndicator, StyleSheet, Text, View } from 'react-native';

import { ApiError, describeError, getCurrentRide, getMe, NetworkError, park } from '../api';
import { useSession } from '../session';
import { colors, radius, type } from '../theme';
import { Badge, Button } from '../ui';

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
        <View style={styles.body}>
          <ActivityIndicator size="large" color={colors.primary} style={styles.spinner} />
          <Text style={type.display}>Locking the bike…</Text>
          <Text style={type.body}>Checking the spot and waiting for the bike to lock. Keep the bike in the bay.</Text>
        </View>
      )}
      {phase.state === 'ended' && (
        <>
          <View style={styles.body}>
            <Badge symbol="✓" tone="success" />
            <Text style={type.display}>Thanks for riding</Text>
            <Text style={type.body}>The bike is locked and your ride has ended.</Text>
            <View style={styles.receipt}>
              <View style={styles.receiptRow}>
                <Text style={type.small}>Parked at</Text>
                <Text style={styles.receiptValue}>{spot}</Text>
              </View>
              {phase.chargedCents !== null && (
                <View style={[styles.receiptRow, styles.receiptLast]}>
                  <Text style={type.small}>Charged</Text>
                  <Text style={styles.receiptValue}>{formatMoney(phase.chargedCents)}</Text>
                </View>
              )}
            </View>
          </View>
          <View style={styles.actions}>
            <Button title="Done" onPress={() => router.replace('/')} />
          </View>
        </>
      )}
      {phase.state === 'failed' && (
        <>
          <View style={styles.body}>
            <Badge symbol="P" tone="warning" />
            <Text style={type.display}>You can&apos;t park here</Text>
            <Text style={type.body}>Your ride is still running.</Text>
            <View style={styles.reason}>
              <Text style={type.body}>{phase.message}</Text>
            </View>
          </View>
          <View style={styles.actions}>
            <Button title="Scan another spot" onPress={() => router.replace({ pathname: '/park', params: { rideId } })} />
            <Button title="Try this spot again" variant="secondary" onPress={retry} />
            <Button title="Back to ride" variant="link" onPress={() => router.replace('/ride')} />
          </View>
        </>
      )}
    </View>
  );
};

export default EndingScreen;

const styles = StyleSheet.create({
  container: { flex: 1, padding: 24, paddingBottom: 28, backgroundColor: colors.background },
  body: { flex: 1, justifyContent: 'center', gap: 14 },
  spinner: { alignSelf: 'flex-start', transform: [{ scale: 1.4 }], marginBottom: 8 },
  receipt: { borderWidth: 1, borderColor: colors.divider, borderRadius: radius.card, marginTop: 6 },
  receiptRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    padding: 14,
    borderBottomWidth: 1,
    borderBottomColor: colors.surface,
  },
  receiptLast: { borderBottomWidth: 0 },
  receiptValue: { fontSize: 15, fontWeight: '600', color: colors.ink },
  reason: { borderWidth: 2, borderColor: colors.warning, backgroundColor: '#FFFBF5', borderRadius: radius.control, padding: 14 },
  actions: { gap: 10 },
});
