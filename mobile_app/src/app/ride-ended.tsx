import { useLocalSearchParams, useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';

import { describeError, getRide, Ride } from '../api';
import { useSession } from '../session';
import { colors, radius, type } from '../theme';
import { Badge, Banner, Button } from '../ui';

const formatMoney = (cents: number) => `Rs ${(cents / 100).toFixed(2)}`;

const formatTime = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '—';

// Shown when the backend ended the ride: the bike left the service area, sounded its siren,
// and locked at its next stop. The ride is flagged for an operator to review.
const RideEndedScreen = () => {
  const router = useRouter();
  const { token } = useSession();
  const { rideId } = useLocalSearchParams<{ rideId: string }>();
  const [ride, setRide] = useState<Ride | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!token || !rideId) return;
    getRide(token, Number(rideId))
      .then(setRide)
      .catch((e) => setError(describeError(e)));
  }, [token, rideId]);

  return (
    <View style={styles.container}>
      <View style={styles.body}>
        <Badge symbol="!" tone="danger" />
        <Text style={type.display}>Your ride was ended</Text>
        <Text style={type.body}>
          The bike stayed outside the service area, so it sounded its siren and locked when it stopped.
        </Text>

        <View style={styles.receipt}>
          <View style={styles.row}>
            <Text style={type.small}>Ride</Text>
            <Text style={styles.value}>#{rideId}</Text>
          </View>
          <View style={styles.row}>
            <Text style={type.small}>Ended at</Text>
            <Text style={styles.value}>{formatTime(ride?.ended_at)}</Text>
          </View>
          <View style={[styles.row, styles.last]}>
            <Text style={type.small}>Fare so far</Text>
            <Text style={styles.value}>
              {ride?.fare_cents !== null && ride?.fare_cents !== undefined ? formatMoney(ride.fare_cents) : '—'}
            </Text>
          </View>
        </View>

        {ride?.flagged_for_review !== false && (
          <Banner tone="warning" title="Under review">
            An operator will review this ride. Any change to the fare or a penalty will show in your wallet.
          </Banner>
        )}
        {error && <Banner tone="danger">{error}</Banner>}
      </View>

      <View style={styles.actions}>
        <Button title="Back to home" onPress={() => router.replace('/')} />
      </View>
    </View>
  );
};

export default RideEndedScreen;

const styles = StyleSheet.create({
  container: { flex: 1, padding: 24, paddingBottom: 28, backgroundColor: colors.background },
  body: { flex: 1, justifyContent: 'center', gap: 14 },
  receipt: { borderWidth: 1, borderColor: colors.divider, borderRadius: radius.card, marginTop: 6 },
  row: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    padding: 14,
    borderBottomWidth: 1,
    borderBottomColor: colors.surface,
  },
  last: { borderBottomWidth: 0 },
  value: { fontSize: 15, fontWeight: '600', color: colors.ink },
  actions: { gap: 10 },
});
