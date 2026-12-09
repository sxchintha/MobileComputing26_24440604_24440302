import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';

import { SessionProvider, useSession } from '../session';

const Routes = () => {
  const { token, loading } = useSession();
  if (loading) return null;

  return (
    <Stack screenOptions={{ title: 'Bike Share' }}>
      <Stack.Protected guard={!!token}>
        <Stack.Screen name="index" />
        <Stack.Screen name="scan" options={{ title: 'Scan bike' }} />
        <Stack.Screen name="unlock" options={{ title: 'Unlock', headerBackVisible: false }} />
        <Stack.Screen name="ride" options={{ title: 'Ride', headerBackVisible: false }} />
        <Stack.Screen name="park" options={{ title: 'Scan parking spot' }} />
        <Stack.Screen name="ending" options={{ title: 'End ride', headerBackVisible: false }} />
      </Stack.Protected>
      <Stack.Protected guard={!token}>
        <Stack.Screen name="login" options={{ title: 'Sign in' }} />
      </Stack.Protected>
    </Stack>
  );
};

const RootLayout = () => {
  return (
    <SessionProvider>
      <Routes />
      <StatusBar style="dark" />
    </SessionProvider>
  );
};

export default RootLayout;
