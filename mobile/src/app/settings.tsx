import { router, useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { Alert, ScrollView, Switch, TextInput, View } from 'react-native';

import { UpiListener } from '../../modules/upi-listener';
import { Body, Button, Card, Muted, Title, useTheme } from '../components/ui';
import { flush, setSmsAlerts, smsAlertsEnabled } from '../ingestion/sync';
import { api, ApiError, type Subscription } from '../lib/api';
import { endSession } from '../lib/session';
import { paidReminderOn, setPaidReminder } from '../nudge/reminder';
import { nudgePermissions } from '../nudge/sync';

const fmt = (iso: string | null) =>
  iso ? new Date(iso).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' }) : '—';

const showError = (title: string, e: unknown) =>
  Alert.alert(title, e instanceof ApiError ? e.message : 'Something went wrong. Please try again.');

export default function Settings() {
  const t = useTheme();
  const [sub, setSub] = useState<Subscription | null>(null);
  const [subFailed, setSubFailed] = useState(false);
  const [perms, setPerms] = useState(nudgePermissions());
  const [daily, setDaily] = useState('');
  const [weekly, setWeekly] = useState('');
  const [monthly, setMonthly] = useState('');
  const [sms, setSms] = useState(smsAlertsEnabled);
  const [reminder, setReminder] = useState(paidReminderOn);
  const [signingOut, setSigningOut] = useState(false);

  useFocusEffect(useCallback(() => {
    setPerms(nudgePermissions());
    setSms(smsAlertsEnabled());
    setReminder(paidReminderOn());
    api.subscription()
      .then((s) => { setSub(s); setSubFailed(false); })
      .catch(() => setSubFailed(true));
  }, []));

  async function saveLimits() {
    const entries = [['DAILY', daily], ['WEEKLY', weekly], ['MONTHLY', monthly]] as const;
    try {
      for (const [period, value] of entries) {
        const n = Number(value);
        if (value && n > 0) await api.setBudget(period, n);
      }
      Alert.alert('Limits saved');
    } catch (e) {
      showError('Limits not saved', e);
    }
  }

  function toggleSms(v: boolean) {
    setSms(v);
    setSmsAlerts(v);
  }

  function confirmCancel() {
    const trial = sub?.status === 'trial';
    Alert.alert(
      'Cancel Premium?',
      trial
        ? `You won't be charged again. Premium stays on until ${fmt(sub?.trial_end_date ?? null)}.`
        : `AutoPay stops now. Premium stays on until ${fmt(sub?.renews_at ?? null)}.`,
      [
        { text: 'Keep Premium', style: 'cancel' },
        { text: 'Cancel', style: 'destructive', onPress: async () => {
          try {
            await api.cancel();
          } catch (e) {
            showError('Not cancelled yet', e);
          }
          // After an error too: it may have worked with only the answer lost.
          api.subscription().then(setSub).catch(() => setSubFailed(true));
        } },
      ],
    );
  }

  async function signOut(everywhere: boolean) {
    setSigningOut(true);
    await flush(); // payments already tracked belong to this account
    try {
      await api.logout(everywhere);
    } catch (e) {
      // Signing out this phone works offline. Other devices need the server.
      if (everywhere && !(e instanceof ApiError && e.status === 401)) {
        setSigningOut(false);
        showError('Not signed out', e);
        return;
      }
    }
    await endSession();
  }

  function confirmSignOut(everywhere: boolean) {
    Alert.alert(
      everywhere ? 'Sign out of all devices?' : 'Sign out?',
      "Payments won't be added to your account until you sign in again.",
      [
        { text: 'Stay signed in', style: 'cancel' },
        { text: 'Sign out', style: 'destructive', onPress: () => void signOut(everywhere) },
      ],
    );
  }

  const live = sub && ['trial', 'active', 'past_due'].includes(sub.status);

  return (
    <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 110 }}>
      <Card>
        <Title>Subscription</Title>
        <Body>Status: {sub?.status ?? (subFailed ? "couldn't load, check your connection" : '…')}{sub?.status === 'past_due' ? ' (last AutoPay debit failed, retrying)' : ''}</Body>
        {live && <Body>Renews on {fmt(sub!.renews_at)}</Body>}
        {sub?.status === 'cancelled' && <Body>Premium until {fmt(sub.access_until)}</Body>}
        {live
          ? <Button kind="danger" label="Cancel subscription" onPress={confirmCancel} />
          : sub && !sub.premium && <Button label={sub.trial_available ? 'Start ₹1 trial' : 'Get Premium'} onPress={() => router.push('/paywall')} />}
      </Card>

      <Card>
        <Title>Spending limits</Title>
        {([['Daily', daily, setDaily], ['Weekly', weekly, setWeekly], ['Monthly', monthly, setMonthly]] as const).map(
          ([label, value, set]) => (
            <TextInput key={label} value={value} onChangeText={set} keyboardType="numeric"
              placeholder={`${label} limit (₹)`} placeholderTextColor={t.muted}
              style={{ color: t.text, borderColor: t.line, borderWidth: 1, borderRadius: 12, padding: 12, marginBottom: 8 }} />
          ))}
        <Muted>You'll be nudged at 80% of the daily limit.</Muted>
        <Button label="Save limits" onPress={saveLimits} />
      </Card>

      {perms.supported && (
        <Card>
          <Title>Permissions</Title>
          <Button kind="secondary" label={`Notification access: ${perms.notifications ? 'on' : 'off'}`}
            onPress={() => UpiListener?.openNotificationAccessSettings()} />
          <Button kind="secondary" label={`Usage access: ${perms.usage ? 'on' : 'off'}`}
            onPress={() => UpiListener?.openUsageAccessSettings()} />
          <Button kind="secondary" label={`Display over apps: ${perms.overlay ? 'on' : 'off'}`}
            onPress={() => UpiListener?.openOverlaySettings()} />
          <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginTop: 12 }}>
            <Body style={{ flex: 1 }}>Also read bank alerts in SMS notifications</Body>
            <Switch value={sms} onValueChange={toggleSms} />
          </View>
          <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginTop: 12 }}>
            <Body style={{ flex: 1 }}>Remind me to add payments that had no alert</Body>
            <Switch value={reminder} onValueChange={(v) => void setPaidReminder(v).then(setReminder)} />
          </View>
          {reminder && !perms.usage && <Muted>Needs usage access, to see when you leave a UPI app.</Muted>}
          <Button kind="secondary" label="Preview the pause screen"
            onPress={() => UpiListener?.previewNudge('Only ₹140 left in today\'s budget.')} />
        </Card>
      )}

      <Card>
        <Title>Account</Title>
        <Button kind="secondary" label={signingOut ? 'Signing out…' : 'Sign out'} disabled={signingOut}
          onPress={() => confirmSignOut(false)} />
        <Button kind="secondary" label="Sign out of all devices" disabled={signingOut} onPress={() => confirmSignOut(true)} />
        <Button kind="danger" label="Delete account" disabled={signingOut} onPress={() => router.push('/delete-account')} />
      </Card>
    </ScrollView>
  );
}
