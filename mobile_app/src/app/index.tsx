import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useState } from 'react';
import { Button, StyleSheet, Text, View } from 'react-native';

import { ApiError, describeError, getCurrentRide, getMe, Me, Ride } from '../api';
import { useSession } from '../session';

const formatMoney = (cents: number) => `Rs ${(cents / 100).toFixed(2)}`;

const HomeScreen = () => {
  const router = useRouter();
  const { token, signOut } = useSession();
  const [me, setMe] = useState<Me | null>(null);
  const [ride, setRide] = useState<Ride | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!token) return;
    try {
      const [meResult, rideResult] = await Promise.all([getMe(token), getCurrentRide(token)]);
      setMe(meResult);
      setRide(rideResult);
      setError(null);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) await signOut();
      else setError(describeError(e));
    }
  }, [token, signOut]);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load]),
  );

  return (
    <View style={styles.container}>
      {me && (
        <View style={styles.card}>
          <Text style={styles.title}>{me.email}</Text>
          <Text>Wallet: {formatMoney(me.wallet_cents)}</Text>
          <Text>Package: {me.active_package ?? 'none'}</Text>
        </View>
      )}
      {error && <Text style={styles.error}>{error}</Text>}
      {ride ? (
        <View style={styles.card}>
          <Text style={styles.title}>
            {ride.status === 'pending_unlock' ? 'Unlocking your bike…' : 'Ride in progress'}
          </Text>
          <Button
            title={ride.status === 'pending_unlock' ? 'Check unlock' : 'View ride'}
            onPress={() => router.push(ride.status === 'pending_unlock' ? '/unlock' : '/ride')}
          />
        </View>
      ) : (
        <Button title="Scan a bike" onPress={() => router.push('/scan')} disabled={!me} />
      )}
      <Button title="Sign out" color="#666" onPress={signOut} />
    </View>
  );
};

export default HomeScreen;

const styles = StyleSheet.create({
  container: { flex: 1, justifyContent: 'center', gap: 16, padding: 24 },
  card: { gap: 6, padding: 16, borderRadius: 8, borderWidth: 1, borderColor: '#ccc' },
  title: { fontSize: 18, fontWeight: '600' },
  error: { color: '#b00020' },
});
