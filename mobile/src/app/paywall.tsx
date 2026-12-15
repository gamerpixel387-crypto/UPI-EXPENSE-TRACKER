import { router } from 'expo-router';
import { useState } from 'react';
import { ScrollView, View } from 'react-native';
import RazorpayCheckout from 'react-native-razorpay';

import { Body, Button, Card, Muted, Title, useTheme } from '../components/ui';
import { api, ApiError } from '../lib/api';

const FEATURES = [
  'A 5-second pause with your remaining budget before you pay in GPay, PhonePe or Paytm',
  'Unlimited voice questions in English, Hindi, Hinglish, Tamil or Telugu',
  'Loan prepayment and savings simulators',
  'Cheaper alternatives for your top spending habits',
];

export default function Paywall() {
  const t = useTheme();
  const [plan, setPlan] = useState<'monthly' | 'yearly'>('monthly');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function start() {
    setBusy(true);
    setMessage(null);
    try {
      const co = await api.checkout(plan);
      // Checkout handles the UPI AutoPay mandate: the user approves it in their UPI app.
      await RazorpayCheckout.open({
        key: co.key_id,
        subscription_id: co.subscription_id,
        name: 'UPI Expense Tracker',
        description: co.trial_amount_rupees ? `₹1 today, then ${plan === 'monthly' ? '₹99/month' : '₹799/year'}` : undefined,
        theme: { color: t.accent },
      });
      // The webhook is the source of truth; poll briefly for the state change.
      for (let i = 0; i < 10; i++) {
        const s = await api.subscription();
        if (s.premium) {
          router.replace('/');
          return;
        }
        await new Promise((r) => setTimeout(r, 1500));
      }
      setMessage('Payment received. Premium will switch on in a moment.');
    } catch (e) {
      setMessage(e instanceof ApiError ? e.message : 'Payment was cancelled or failed. You have not been charged.');
    } finally {
      setBusy(false);
    }
  }

  const renewal = new Date(Date.now() + 7 * 86400_000).toLocaleDateString('en-IN', { day: 'numeric', month: 'long' });

  return (
    <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 110 }}>
      <Card>
        <Title>Try Premium for ₹1</Title>
        {FEATURES.map((f) => <Body key={f} style={{ marginBottom: 6 }}>• {f}</Body>)}
      </Card>

      <View style={{ flexDirection: 'row', gap: 12 }}>
        {(['monthly', 'yearly'] as const).map((p) => (
          <View key={p} style={{ flex: 1 }}>
            <Button kind={plan === p ? 'primary' : 'secondary'} onPress={() => setPlan(p)}
              label={p === 'monthly' ? '₹99 / month' : '₹799 / year'} />
          </View>
        ))}
      </View>

      <Card style={{ marginTop: 12 }}>
        <Body>
          Pay ₹1 today via UPI AutoPay. Your plan renews automatically on {renewal} at{' '}
          {plan === 'monthly' ? '₹99 every month' : '₹799 every year'} unless you cancel before then.
        </Body>
        <Muted style={{ marginTop: 8 }}>
          Cancel any time in Settings with one tap. Cancelling during the trial means you are never charged {plan === 'monthly' ? '₹99' : '₹799'}.
        </Muted>
      </Card>

      {message && <Muted style={{ color: t.danger, marginBottom: 8 }}>{message}</Muted>}
      <Button label={busy ? 'Opening UPI…' : 'Start ₹1 trial'} disabled={busy} onPress={start} />
      <Button kind="secondary" label="Not now" onPress={() => (router.canGoBack() ? router.back() : router.replace('/'))} />
    </ScrollView>
  );
}
