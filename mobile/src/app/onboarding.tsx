import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { AppState, ScrollView, TextInput } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { UpiListener } from '../../modules/upi-listener';
import { SignIn } from '../components/SignIn';
import { Body, Button, Card, Muted, Title, useTheme } from '../components/ui';
import { api, type Leak, type Subscription } from '../lib/api';
import { useSignedIn } from '../lib/session';
import { nudgePermissions } from '../nudge/sync';

/**
 * Onboarding: sign in -> income -> notification access (Android) -> instant 30-day
 * leak audit (the free "aha" moment) -> optional paywall. Account Aggregator linking
 * for statement history would slot in before the audit. Returning users who already
 * gave access go straight to Today.
 */
export default function Onboarding() {
  const t = useTheme();
  const signedIn = useSignedIn();
  const [current, setStep] = useState<'signIn' | 'income' | 'access' | 'audit'>('signIn');
  const step = signedIn ? current : 'signIn';
  const [income, setIncome] = useState('');
  const [perms, setPerms] = useState(nudgePermissions());
  const [leaks, setLeaks] = useState<Leak[] | null>(null);
  const [sub, setSub] = useState<Subscription | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const sub = AppState.addEventListener('change', (s) => s === 'active' && setPerms(nudgePermissions()));
    return () => sub.remove();
  }, []);

  function onSignedIn(isNew: boolean) {
    if (isNew) setStep('income');
    else if (perms.supported && !perms.notifications) setStep('access');
    else router.replace('/');
  }

  function askForAccess() {
    if (perms.supported) setStep('access');
    else void runAudit();
  }

  async function saveIncome() {
    setError(null);
    try {
      await api.updateMe({ monthly_income: Number(income) });
      askForAccess();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save. Please try again.');
    }
  }

  async function runAudit() {
    setStep('audit');
    api.subscription().then(setSub).catch(() => {}); // only decides the button below
    try {
      setLeaks((await api.leakAudit()).leaks);
    } catch {
      setLeaks([]);
    }
  }

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: t.bg }}>
      <ScrollView contentContainerStyle={{ padding: 20 }} keyboardShouldPersistTaps="handled">
        {step === 'signIn' && <SignIn onDone={onSignedIn} />}

        {step === 'income' && (
          <Card>
            <Title>What do you take home each month?</Title>
            <Body>Optional. The assistant uses it to work out a monthly budget for you.</Body>
            <TextInput value={income} onChangeText={setIncome} keyboardType="numeric"
              placeholder="Monthly take-home (₹)" accessibilityLabel="Monthly take-home in rupees" placeholderTextColor={t.muted}
              style={{ color: t.text, borderColor: t.line, borderWidth: 1, borderRadius: 12, padding: 12, marginTop: 16 }} />
            {error && <Muted style={{ color: t.danger, marginTop: 8 }}>{error}</Muted>}
            <Button label="Continue" disabled={!(Number(income) > 0)} onPress={saveIncome} />
            <Button kind="secondary" label="Skip" onPress={askForAccess} />
          </Card>
        )}

        {step === 'access' && (
          <Card>
            <Title>Let the app see payment alerts</Title>
            <Body>
              We read notifications from UPI and bank apps only, to log each payment's amount and payee.
              The text is processed on this phone; only the amount, payee and time are saved to your account.
            </Body>
            <Button label={perms.notifications ? 'Notification access on ✓' : 'Allow notification access'}
              kind={perms.notifications ? 'secondary' : 'primary'}
              onPress={() => UpiListener?.openNotificationAccessSettings()} />
            <Muted style={{ marginTop: 16 }}>For the pre-payment pause (Premium):</Muted>
            <Button kind="secondary" label={perms.usage ? 'Usage access on ✓' : 'Allow usage access (see when a UPI app opens)'}
              onPress={() => UpiListener?.openUsageAccessSettings()} />
            <Button kind="secondary" label={perms.overlay ? 'Display over apps on ✓' : 'Allow display over other apps'}
              onPress={() => UpiListener?.openOverlaySettings()} />
            <Button label="Show my spending audit" onPress={runAudit} />
          </Card>
        )}

        {step === 'audit' && (
          <Card>
            <Title>Your last 30 days</Title>
            {leaks === null && <Muted>Scanning…</Muted>}
            {leaks?.length === 0 && (
              <Body>No history yet. As payments come in, your top spending leaks will show up here within 48 hours.</Body>
            )}
            {leaks?.map((l) => <Body key={l.label} style={{ marginBottom: 10 }}>{l.headline}</Body>)}
            {!sub?.premium && (
              <Button label={sub?.trial_available ? 'Start ₹1 trial for live nudges' : 'Get live nudges with Premium'}
                onPress={() => router.replace('/paywall')} />
            )}
            <Button kind="secondary" label={sub?.premium ? 'Go to Today' : 'Maybe later'} onPress={() => router.replace('/')} />
          </Card>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}
