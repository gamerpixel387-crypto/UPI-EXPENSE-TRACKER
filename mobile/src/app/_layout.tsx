import { router, Stack, usePathname } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { useEffect } from 'react';
import { AppState } from 'react-native';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { VoiceButton } from '../components/VoiceButton';
import { useTheme } from '../components/ui';
import { drainNative, flush, startIngestion } from '../ingestion/sync';
import '../lib/erase'; // erases this phone's copy when the server says the account is gone
import { useSignedIn } from '../lib/session';
import { clearNudgeState } from '../nudge/sync';

// Opening a link to another screen (the "Just paid?" reminder) keeps Today behind it.
export const unstable_settings = { anchor: 'index' };

export default function RootLayout() {
  const t = useTheme();
  const signedIn = useSignedIn();
  const path = usePathname();

  // At launch, after signing out, when the server ends the session, or when a link
  // (such as the "Just paid?" reminder) opens another screen while signed out.
  useEffect(() => {
    if (signedIn || path === '/onboarding') return;
    clearNudgeState();
    if (router.canDismiss()) router.dismissAll();
    router.replace('/onboarding');
  }, [signedIn, path]);

  useEffect(() => {
    // Start listening right away: payments made during onboarding are queued
    // locally and sent once the account exists.
    const stop = startIngestion();
    const sub = AppState.addEventListener('change', (s) => {
      if (s === 'active') {
        drainNative();
        void flush();
      }
    });
    return () => {
      stop();
      sub.remove();
    };
  }, []);

  return (
    <SafeAreaProvider>
      <StatusBar style="auto" />
      <Stack
        screenOptions={{
          headerStyle: { backgroundColor: t.bg },
          headerTintColor: t.text,
          contentStyle: { backgroundColor: t.bg },
          headerShadowVisible: false,
        }}>
        <Stack.Screen name="index" options={{ title: 'Today' }} />
        <Stack.Screen name="onboarding" options={{ headerShown: false }} />
        <Stack.Screen name="paywall" options={{ title: 'Go Premium', presentation: 'modal' }} />
        <Stack.Screen name="settings" options={{ title: 'Settings' }} />
        <Stack.Screen name="delete-account" options={{ title: 'Delete account' }} />
        <Stack.Screen name="add" options={{ title: 'Add expense', presentation: 'modal' }} />
      </Stack>
      {signedIn && <VoiceButton onPaywall={() => router.push('/paywall')} />}
    </SafeAreaProvider>
  );
}
