import { useLocalSearchParams, useRouter } from 'expo-router';

import QrInput from '../QrInput';

const ParkScreen = () => {
  const router = useRouter();
  const { rideId } = useLocalSearchParams<{ rideId: string }>();

  return (
    <QrInput
      example="SPOT-021"
      title="Scan the QR on the parking post"
      hint="Park the bike in the bay first. The spot must be free."
      onCode={(spot) => router.replace({ pathname: '/ending', params: { rideId, spot } })}
    />
  );
};

export default ParkScreen;
