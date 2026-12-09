import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { Button, StyleSheet, Text, View } from 'react-native';

import { describeError, getCurrentRide, Ride } from '../api';
import { useSession } from '../session';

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

  const startedAt = ride?.started_at ? Date.parse(ride.started_at) : null;

  return (
    <View style={styles.container}>
      <Text style={styles.title}>Ride in progress</Text>
      {startedAt !== null && <Text style={styles.timer}>{formatElapsed(now - startedAt)}</Text>}
      {error && <Text style={styles.error}>{error}</Text>}
      <Text style={styles.hint}>Park the bike in a free spot, then scan the spot&apos;s QR code to end the ride.</Text>
      <Button
        title="End ride"
        onPress={() => router.push({ pathname: '/park', params: { rideId: ride?.id } })}
        disabled={!ride}
      />
    </View>
  );
};

export default RideScreen;

const styles = StyleSheet.create({
  container: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 16, padding: 24 },
  title: { fontSize: 22, fontWeight: '600' },
  timer: { fontSize: 48, fontVariant: ['tabular-nums'] },
  hint: { textAlign: 'center' },
  error: { color: '#b00020' },
});
