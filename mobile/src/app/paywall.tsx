import { router } from 'expo-router';
import { useCallback, useEffect, useState } from 'react';
import { ScrollView, View } from 'react-native';
import RazorpayCheckout from 'react-native-razorpay';

import { Body, Button, Card, Muted, Title, useTheme } from '../components/ui';
import { api, ApiError, type Subscription } from '../lib/api';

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
  // The offer depends on the person, so show no price until we know it.
  const [sub, setSub] = useState<Subscription | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoadError(null);
    api.subscription().then(setSub).catch((e) =>
      setLoadError(e instanceof ApiError ? e.message : 'Something went wrong. Please try again.'));
  }, []);
  useEffect(load, [load]);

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
        description: co.trial_amount_rupees ? `₹1 today, then ${price}/${period}` : `${price}/${period}`,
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

  const trial = sub?.trial_available && !sub.premium;
  const price = plan === 'monthly' ? '₹99' : '₹799';
  const period = plan === 'monthly' ? 'month' : 'year';
  const renewal = new Date(Date.now() + 7 * 86400_000).toLocaleDateString('en-IN', { day: 'numeric', month: 'long' });

  return (
    <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 110 }}>
      <Card>
        <Title>{trial ? 'Try Premium for ₹1' : 'Premium'}</Title>
        {FEATURES.map((f) => <Body key={f} style={{ marginBottom: 6 }}>• {f}</Body>)}
      </Card>

      {loadError && (
        <>
          <Muted style={{ marginBottom: 8 }}>{loadError}</Muted>
          <Button label="Try again" onPress={load} />
        </>
      )}
      {sub?.premium && <Body style={{ marginBottom: 8 }}>You already have Premium.</Body>}

      {sub && !sub.premium && (
        <>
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
              {trial
                ? `Pay ₹1 today via UPI AutoPay. Your plan renews automatically on ${renewal} at ${price} every ${period} unless you cancel before then.`
                : `Pay ${price} today via UPI AutoPay. Your plan renews automatically at ${price} every ${period} until you cancel.`}
            </Body>
            <Muted style={{ marginTop: 8 }}>
              Cancel any time in Settings with one tap.{' '}
              {trial ? `Cancelling during the trial means you are never charged ${price}.` : "You've already used the ₹1 trial."}
            </Muted>
          </Card>

          {message && <Muted style={{ color: t.danger, marginBottom: 8 }}>{message}</Muted>}
          <Button label={busy ? 'Opening UPI…' : trial ? 'Start ₹1 trial' : `Pay ${price} and start`} disabled={busy} onPress={start} />
        </>
      )}
      <Button kind="secondary" label={sub?.premium ? 'Close' : 'Not now'} onPress={() => (router.canGoBack() ? router.back() : router.replace('/'))} />
    </ScrollView>
  );
}
