import { useLocalSearchParams, useRouter } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ActivityIndicator, StyleSheet, Text, View } from 'react-native';

import { ApiError, describeError, getCurrentRide, NetworkError, unlock } from '../api';
import { useSession } from '../session';
import { colors, radius, type } from '../theme';
import { Badge, Button } from '../ui';

// The command lives 30 s and the backend waits 5 s more for the bike's reply.
const WAIT_LIMIT_MS = 40_000;
// Short, because the poll interval is added to the measured time from scan to unlocked.
const POLL_MS = 200;

type Phase =
  | { state: 'working' }
  | { state: 'unlocked'; ms: number }
  | { state: 'failed'; message: string; code?: string };

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

const UnlockScreen = () => {
  const router = useRouter();
  const { token } = useSession();
  // With no code, the screen only waits for an unlock that is already under way.
  const { qr } = useLocalSearchParams<{ qr?: string }>();
  const [phase, setPhase] = useState<Phase>({ state: 'working' });
  const [attempt, setAttempt] = useState(0);
  const [sent, setSent] = useState(false);
  const [waitedS, setWaitedS] = useState(0);
  const startedAt = useRef(0);

  const run = useCallback(
    async (isCancelled: () => boolean) => {
      if (!token) return;
      startedAt.current = Date.now();
      const finish = (next: Phase) => {
        if (!isCancelled()) setPhase(next);
      };
      const markSent = () => {
        if (!isCancelled()) setSent(true);
      };

      if (qr) {
        try {
          await unlock(token, qr);
        } catch (e) {
          // A retry after a lost reply finds the ride already open: keep waiting for it, never unlock twice.
          const alreadyOpen = e instanceof ApiError && e.code === 'ride_already_open';
          // On a network error the request may still have reached the backend, so the ride check below decides.
          if (!alreadyOpen && !(e instanceof NetworkError)) {
            finish({ state: 'failed', message: describeError(e), code: e instanceof ApiError ? e.code : undefined });
            return;
          }
        }
        markSent();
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
    setSent(false);
    setWaitedS(0);
    setAttempt((n) => n + 1);
  };

  useEffect(() => {
    let cancelled = false;
    run(() => cancelled);
    return () => {
      cancelled = true;
    };
  }, [run, attempt]);

  useEffect(() => {
    if (phase.state !== 'working') return;
    const timer = setInterval(() => {
      if (startedAt.current) setWaitedS(Math.max(0, Math.round((Date.now() - startedAt.current) / 1000)));
    }, 1000);
    return () => clearInterval(timer);
  }, [phase.state]);

  if (phase.state === 'failed' && phase.code === 'bike_unavailable') {
    return (
      <View style={styles.container}>
        <View style={styles.body}>
          <Badge symbol="⊘" tone="neutral" />
          <Text style={type.display}>This bike is unavailable</Text>
          <Text style={type.body}>It can&apos;t be rented right now. Please choose another bike. You haven&apos;t been charged.</Text>
        </View>
        <View style={styles.actions}>
          <Button title="Scan another bike" onPress={() => router.replace('/scan')} />
          <Button title="Back to home" variant="secondary" onPress={() => router.replace('/')} />
        </View>
      </View>
    );
  }

  return (
    <View style={styles.container}>
      {phase.state === 'working' && (
        <View style={styles.body}>
          <ActivityIndicator size="large" color={colors.primary} style={styles.spinner} />
          <Text style={type.display}>Unlocking…</Text>
          <Text style={type.body}>Stay near the bike. On weak signal this can take up to 30 seconds.</Text>
          <View style={styles.steps}>
            <Step label="Request sent" status={sent ? 'done' : 'active'} />
            <Step label="Waiting for the bike to reply" status={sent ? 'active' : 'todo'} detail={sent ? `${waitedS} s` : undefined} />
            <Step label="Lock open, ride starts" status="todo" />
          </View>
        </View>
      )}
      {phase.state === 'unlocked' && (
        <>
          <View style={styles.body}>
            <Badge symbol="✓" tone="success" />
            <Text style={type.display}>Unlocked</Text>
            <Text style={type.body}>Your ride has started. {(phase.ms / 1000).toFixed(2)} s from scan.</Text>
          </View>
          <View style={styles.actions}>
            <Button title="Go to ride" onPress={() => router.replace('/ride')} />
          </View>
        </>
      )}
      {phase.state === 'failed' && (
        <>
          <View style={styles.body}>
            <Badge symbol="!" tone="warning" />
            <Text style={type.display}>Not unlocked</Text>
            <Text style={type.body}>{phase.message}</Text>
            <View style={styles.tip}>
              <Text style={type.label}>Try this</Text>
              <Text style={type.small}>Move closer to the bike and try again, or pick another bike nearby.</Text>
            </View>
          </View>
          <View style={styles.actions}>
            <Button title="Try again" onPress={retry} />
            <Button title="Choose another bike" variant="secondary" onPress={() => router.replace('/')} />
          </View>
        </>
      )}
    </View>
  );
};

const Step = ({ label, status, detail }: { label: string; status: 'done' | 'active' | 'todo'; detail?: string }) => (
  <View style={styles.step}>
    <View style={[styles.dot, status === 'done' && styles.dotDone, status === 'active' && styles.dotActive]}>
      {status === 'done' && <Text style={styles.dotTick}>✓</Text>}
    </View>
    <Text style={[styles.stepLabel, status === 'active' && styles.stepActive, status === 'todo' && styles.stepTodo]}>{label}</Text>
    {detail && <Text style={styles.stepDetail}>{detail}</Text>}
  </View>
);

export default UnlockScreen;

const styles = StyleSheet.create({
  container: { flex: 1, padding: 24, paddingBottom: 28, backgroundColor: colors.background },
  body: { flex: 1, justifyContent: 'center', gap: 14 },
  spinner: { alignSelf: 'flex-start', transform: [{ scale: 1.4 }], marginBottom: 8 },
  steps: { marginTop: 10, borderWidth: 1, borderColor: colors.divider, borderRadius: radius.card, padding: 16, gap: 14 },
  step: { flexDirection: 'row', alignItems: 'center', gap: 12 },
  dot: { width: 24, height: 24, borderRadius: 12, borderWidth: 2, borderColor: colors.border, alignItems: 'center', justifyContent: 'center' },
  dotDone: { backgroundColor: colors.primary, borderColor: colors.primary },
  dotActive: { borderColor: colors.primary, borderWidth: 3 },
  dotTick: { color: '#FFFFFF', fontSize: 13, fontWeight: '700' },
  stepLabel: { fontSize: 15, color: colors.ink, flex: 1 },
  stepActive: { fontWeight: '600' },
  stepTodo: { color: colors.muted },
  stepDetail: { fontSize: 13, color: colors.muted, fontVariant: ['tabular-nums'] },
  tip: { backgroundColor: colors.surface, borderRadius: radius.control, padding: 14, gap: 4, marginTop: 4 },
  actions: { gap: 10 },
});
