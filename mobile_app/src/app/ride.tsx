import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { describeError, getCurrentRide, getRide, Ride } from '../api';
import { useSession } from '../session';
import { colors, radius, type } from '../theme';
import { Banner, Button } from '../ui';

// While riding, the app checks every few seconds whether the backend has ended the ride (theft lock).
const CHECK_MS = 5_000;

const formatElapsed = (ms: number) => {
  const total = Math.max(0, Math.floor(ms / 1000));
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(Math.floor(total / 60))}:${pad(total % 60)}`;
};

const RideScreen = () => {
  const router = useRouter();
  const { token } = useSession();
  const [ride, setRide] = useState<Ride | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());

  useFocusEffect(
    useCallback(() => {
      if (!token) return;
      getCurrentRide(token)
        .then((current) => (current ? setRide(current) : router.replace('/')))
        .catch((e) => setError(describeError(e)));
    }, [token, router]),
  );

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  // The ride can end without the rider: the bike left the service area and locked at its next stop.
  // Checked only while this screen is shown; once the rider opens park and its summary on top,
  // the parked ride must not send them home from there.
  const rideId = ride?.id;
  const leaving = useRef(false);
  useFocusEffect(
    useCallback(() => {
      if (!token || rideId === undefined) return;
      const timer = setInterval(async () => {
        if (leaving.current) return;
        try {
          if ((await getCurrentRide(token)) !== null) return;
          const ended = await getRide(token, rideId);
          leaving.current = true;
          if (ended.end_reason === 'system_theft') {
            router.replace({ pathname: '/ride-ended', params: { rideId: String(rideId) } });
          } else {
            router.replace('/');
          }
        } catch {
          // Offline or a failed request: keep the ride screen and try again on the next check.
        }
      }, CHECK_MS);
      return () => clearInterval(timer);
    }, [token, rideId, router]),
  );

  const startedAt = ride?.started_at ? Date.parse(ride.started_at) : null;

  return (
    <View style={styles.container}>
      <View style={styles.body}>
        <View style={styles.status}>
          <View style={styles.statusDot} />
          <Text style={styles.statusText}>Ride in progress</Text>
        </View>
        <Text style={type.small}>Time riding</Text>
        <Text style={styles.timer}>{startedAt !== null ? formatElapsed(now - startedAt) : '--:--'}</Text>
        {error && <Banner tone="danger">{error}</Banner>}
        <Banner tone="info" title="Ending your ride">
          Park the bike in a free spot inside the service area, then scan the spot&apos;s QR code.
        </Banner>
      </View>
      <View style={styles.sheet}>
        <Button
          title="End ride · scan a parking spot"
          variant="dark"
          onPress={() => router.push({ pathname: '/park', params: { rideId: ride?.id } })}
          disabled={!ride}
        />
      </View>
    </View>
  );
};

export default RideScreen;

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: colors.screen },
  body: { flex: 1, padding: 24, justifyContent: 'center', gap: 10 },
  status: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    alignSelf: 'flex-start',
    backgroundColor: colors.primarySoft,
    borderRadius: radius.pill,
    paddingVertical: 6,
    paddingHorizontal: 12,
    marginBottom: 8,
  },
  statusDot: { width: 8, height: 8, borderRadius: 4, backgroundColor: colors.primary },
  statusText: { fontSize: 14, fontWeight: '600', color: colors.primaryPressed },
  timer: { fontSize: 64, fontWeight: '700', color: colors.ink, fontVariant: ['tabular-nums'], marginBottom: 12 },
  sheet: {
    padding: 20,
    paddingBottom: 28,
    backgroundColor: colors.background,
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    borderTopWidth: 1,
    borderColor: colors.divider,
  },
});
