import { useRouter } from 'expo-router';

import QrInput from '../QrInput';

const ScanScreen = () => {
  const router = useRouter();

  return <QrInput example="BIKE-B001" onCode={(qr) => router.replace({ pathname: '/unlock', params: { qr } })} />;
};

export default ScanScreen;
