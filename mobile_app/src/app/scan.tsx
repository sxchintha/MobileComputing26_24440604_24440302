import { useRouter } from 'expo-router';

import QrInput from '../QrInput';

const ScanScreen = () => {
  const router = useRouter();

  return (
    <QrInput
      example="BIKE-B001"
      title="Point at the QR code on the handlebar"
      hint="The code starts with BIKE-. Hold steady, it scans by itself."
      onCode={(qr) => router.replace({ pathname: '/unlock', params: { qr } })}
    />
  );
};

export default ScanScreen;
