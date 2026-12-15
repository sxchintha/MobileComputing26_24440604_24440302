import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';

import { SessionProvider, useSession } from '../session';
import { colors } from '../theme';

const Routes = () => {
  const { token, loading } = useSession();
  if (loading) return null;

  return (
    <Stack
      screenOptions={{
        title: 'Bike Share',
        headerStyle: { backgroundColor: colors.background },
        headerTintColor: colors.ink,
        headerTitleStyle: { fontWeight: '600' },
        headerShadowVisible: false,
        contentStyle: { backgroundColor: colors.background },
      }}
    >
      <Stack.Protected guard={!!token}>
        <Stack.Screen name="index" />
        <Stack.Screen
          name="scan"
          options={{
            title: 'Scan bike',
            headerStyle: { backgroundColor: colors.camera },
            headerTintColor: '#FFFFFF',
          }}
        />
        <Stack.Screen name="unlock" options={{ title: 'Unlock', headerBackVisible: false }} />
        <Stack.Screen name="ride" options={{ title: 'Ride', headerBackVisible: false }} />
        <Stack.Screen
          name="park"
          options={{
            title: 'Scan parking spot',
            headerStyle: { backgroundColor: colors.camera },
            headerTintColor: '#FFFFFF',
          }}
        />
        <Stack.Screen name="ending" options={{ title: 'End ride', headerBackVisible: false }} />
        <Stack.Screen name="ride-ended" options={{ title: 'Ride ended', headerBackVisible: false }} />
      </Stack.Protected>
      <Stack.Protected guard={!token}>
        <Stack.Screen name="login" options={{ headerShown: false }} />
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
