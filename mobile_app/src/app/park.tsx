import { useLocalSearchParams, useRouter } from 'expo-router';

import QrInput from '../QrInput';

const ParkScreen = () => {
  const router = useRouter();
  const { rideId } = useLocalSearchParams<{ rideId: string }>();

  return (
    <QrInput
      example="SPOT-021"
      onCode={(spot) => router.replace({ pathname: '/ending', params: { rideId, spot } })}
    />
  );
};

export default ParkScreen;
