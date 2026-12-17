import { router } from 'expo-router';
import { useState } from 'react';
import { Alert, ScrollView } from 'react-native';

import { Body, Button, Card, Muted, Title } from '../components/ui';
import { api, ApiError } from '../lib/api';
import { accountDeleted } from '../lib/session';

const ERASED = [
  'Every payment, limit, loan and due we have for you',
  'Your phone number, income and settings',
  'Your sign-in, on every device',
];

export default function DeleteAccount() {
  const [busy, setBusy] = useState(false);

  async function remove() {
    setBusy(true);
    try {
      await api.deleteAccount();
    } catch (e) {
      setBusy(false);
      if (e instanceof ApiError && e.status === 0) {
        // The server may have deleted it with only the answer lost. Asking again is safe.
        Alert.alert("We couldn't confirm it", 'Your account may or may not be deleted yet. Check your connection and tap Delete my account again.');
      } else {
        Alert.alert('Account not deleted', e instanceof Error ? e.message : 'Something went wrong. Please try again.');
      }
      return;
    }
    await accountDeleted(); // erases this phone's copy and goes back to the sign-in screen
  }

  function confirm() {
    Alert.alert('Delete your account?', "Your account and data are erased straight away. This can't be undone.", [
      { text: 'Keep my account', style: 'cancel' },
      { text: 'Delete', style: 'destructive', onPress: () => void remove() },
    ]);
  }

  return (
    <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 110 }}>
      <Card>
        <Title>What gets erased</Title>
        {ERASED.map((line) => <Body key={line} style={{ marginBottom: 6 }}>• {line}</Body>)}
        <Body style={{ marginTop: 8 }}>
          If you have Premium, it ends straight away and AutoPay stops. The app also stops reading payment alerts on this phone.
        </Body>
        <Muted style={{ marginTop: 12 }}>
          What stays: your number and internet address, for about a day, to stop misuse of sign-in codes. If you've had the
          ₹1 trial, we keep its date and a scrambled code made from your number until two years after the trial, only so it
          can't be taken twice. A random code for each phone that was signed in also stays for up to 90 days, so that phone
          knows to erase its copy. Razorpay keeps its own records of any Premium payments.
        </Muted>
      </Card>
      <Button kind="danger" label={busy ? 'Deleting…' : 'Delete my account'} disabled={busy} onPress={confirm} />
      <Button kind="secondary" label="Keep my account" disabled={busy}
        onPress={() => (router.canGoBack() ? router.back() : router.replace('/'))} />
    </ScrollView>
  );
}
