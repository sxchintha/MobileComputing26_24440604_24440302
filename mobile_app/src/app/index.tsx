import { useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useState } from 'react';
import { ScrollView, StyleSheet, Text, View } from 'react-native';

import { ApiError, describeError, Geofence, getCurrentRide, getGeofence, getMe, Me, Ride } from '../api';
import { ServiceAreaMap } from '../ServiceAreaMap';
import { useSession } from '../session';
import { colors, radius, type } from '../theme';
import { Banner, Button, Card } from '../ui';

const formatMoney = (cents: number) => `Rs ${(cents / 100).toFixed(2).replace(/\B(?=(\d{3})+(?!\d))/g, ',')}`;

const HomeScreen = () => {
  const router = useRouter();
  const { token, signOut } = useSession();
  const [me, setMe] = useState<Me | null>(null);
  const [ride, setRide] = useState<Ride | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [area, setArea] = useState<Geofence | null>(null);

  const load = useCallback(async () => {
    if (!token) return;
    try {
      const [meResult, rideResult] = await Promise.all([getMe(token), getCurrentRide(token)]);
      setMe(meResult);
      setRide(rideResult);
      setError(null);
      // The map is extra: if the service area can't be loaded, the rest of the screen still works.
      getGeofence()
        .then(setArea)
        .catch(() => undefined);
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

  const unlocking = ride?.status === 'pending_unlock';

  return (
    <View style={styles.screen}>
      <ScrollView contentContainerStyle={styles.content}>
        {error && <Banner tone="danger">{error}</Banner>}

        {me && (
          <View style={styles.wallet}>
            <Text style={styles.walletLabel}>Wallet balance</Text>
            <Text style={styles.walletValue}>{formatMoney(me.wallet_cents)}</Text>
            <Text style={styles.walletEmail}>{me.email}</Text>
          </View>
        )}

        {me && (
          <Card style={styles.row}>
            <Text style={type.small}>Package</Text>
            <Text style={styles.rowValue}>{me.active_package ?? 'Pay per ride'}</Text>
          </Card>
        )}

        {ride && (
          <Card style={unlocking ? styles.unlockingCard : styles.rideCard}>
            <Text style={type.title}>{unlocking ? 'Unlocking your bike…' : 'Ride in progress'}</Text>
            <Text style={type.small}>
              {unlocking ? 'Waiting for the bike to reply.' : 'Your ride is open. End it at a free parking spot.'}
            </Text>
          </Card>
        )}

        {area && (
          <View style={styles.areaBlock}>
            <Text style={type.label}>Service area · {area.name}</Text>
            <ServiceAreaMap polygon={area.polygon} />
          </View>
        )}

        <Banner tone="info">
          End your ride at a free parking spot inside the service area. Leaving the area sounds the bike&apos;s siren.
        </Banner>
      </ScrollView>

      <View style={styles.footer}>
        {ride ? (
          <Button
            title={unlocking ? 'Check unlock' : 'View ride'}
            onPress={() => router.push(unlocking ? '/unlock' : '/ride')}
          />
        ) : (
          <Button title="Scan to unlock" onPress={() => router.push('/scan')} disabled={!me} />
        )}
        <Button title="Sign out" variant="link" onPress={signOut} />
      </View>
    </View>
  );
};

export default HomeScreen;

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.screen },
  content: { padding: 20, gap: 14 },
  wallet: { backgroundColor: colors.primary, borderRadius: 20, padding: 20, gap: 2 },
  walletLabel: { fontSize: 14, color: '#D1FAE5' },
  walletValue: { fontSize: 36, fontWeight: '700', color: '#FFFFFF', fontVariant: ['tabular-nums'] },
  walletEmail: { fontSize: 14, color: '#D1FAE5', marginTop: 6 },
  row: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  rowValue: { fontSize: 16, fontWeight: '600', color: colors.ink },
  rideCard: { borderColor: colors.primary, borderWidth: 2, backgroundColor: colors.primarySoft },
  unlockingCard: { borderColor: colors.border },
  areaBlock: { gap: 8 },
  footer: {
    padding: 20,
    paddingBottom: 28,
    gap: 4,
    backgroundColor: colors.background,
    borderTopWidth: 1,
    borderTopColor: colors.divider,
    borderTopLeftRadius: radius.card,
    borderTopRightRadius: radius.card,
  },
});
