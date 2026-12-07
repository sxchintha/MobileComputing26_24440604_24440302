import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';

const RootLayout = () => {
  return (
    <>
      <Stack screenOptions={{ title: 'Bike Share' }} />
      <StatusBar style="dark" />
    </>
  );
};

export default RootLayout;
