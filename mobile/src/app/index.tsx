import { Link, router, useFocusEffect } from 'expo-router';
import { useCallback, useState } from 'react';
import { AppState, RefreshControl, ScrollView, View } from 'react-native';

import Storage from 'expo-sqlite/kv-store';

import { Body, Button, Card, Gauge, inr, Muted, Title, useTheme } from '../components/ui';
import { UpiListener } from '../../modules/upi-listener';
import { drainNative, flush, onSynced, setSmsAlerts, smsAlertsEnabled } from '../ingestion/sync';
import { api, type BudgetStatus, type Due, type Leak, type Subscription } from '../lib/api';
import { paidReminderOn, setPaidReminder } from '../nudge/reminder';
import { pushNudgeState } from '../nudge/sync';

const LABEL = { DAILY: 'Today', WEEKLY: 'This week', MONTHLY: 'This month' } as const;

export default function Dashboard() {
  const t = useTheme();
  const [status, setStatus] = useState<BudgetStatus | null>(null);
  const [leaks, setLeaks] = useState<Leak[]>([]);
  const [dues, setDues] = useState<Due[]>([]);
  const [sub, setSub] = useState<Subscription | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [sms, setSms] = useState(smsAlertsEnabled);
  const [reminder, setReminder] = useState(paidReminderOn);
  const [hideReminderCard, setHideReminderCard] = useState(() => Storage.getItemSync('reminder_card_hidden') === '1');
  const [offline, setOffline] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);

  const load = useCallback(async () => {
    setRefreshing(true);
    try {
      drainNative();
      await flush();
      const [s, a, d, subscription] = await Promise.all([
        api.budgetStatus(), api.leakAudit(), api.dues(), api.subscription(),
      ]);
      setStatus(s);
      setLeaks(a.leaks);
      setDues(d.dues.slice(0, 3));
      setSub(subscription);
      pushNudgeState(s, subscription.premium);
      setOffline(false);
      setUpdatedAt(new Date());
    } catch {
      setOffline(true);
    } finally {
      setRefreshing(false);
    }
  }, []);

  useFocusEffect(useCallback(() => {
    setSms(smsAlertsEnabled());
    setReminder(paidReminderOn());
    void load();
    // Coming back from a UPI app does not re-focus the screen, so listen for that too.
    const sub = AppState.addEventListener('change', (s) => {
      if (s === 'active') void load();
    });
    const offSynced = onSynced(() => void load());
    return () => {
      sub.remove();
      offSynced();
    };
  }, [load]));

  const overall = status?.budgets.filter((b) => b.category === null) ?? [];

  return (
    <ScrollView
      contentContainerStyle={{ padding: 16, paddingBottom: 110 }}
      refreshControl={<RefreshControl refreshing={refreshing} onRefresh={load} />}>
      {offline && <Muted style={{ marginBottom: 8 }}>Offline: showing the last numbers we had.</Muted>}
      {!offline && updatedAt && (
        <Muted style={{ marginBottom: 8 }}>
          Updated {updatedAt.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit', second: '2-digit' })}
        </Muted>
      )}

      {status?.nudge.should_nudge && status.nudge.message && (
        <Card style={{ borderColor: t.warn, borderWidth: 1 }}>
          <Body style={{ fontWeight: '700', color: t.warn }}>{status.nudge.message}</Body>
          <Muted>You'll get a 5-second pause before paying in a UPI app.</Muted>
        </Card>
      )}

      {UpiListener && !sms && (
        <Card>
          <Title>Track payments automatically</Title>
          <Body>
            Google Pay often sends no notification when you pay. Turn this on to pick up your bank's SMS alerts instead.
          </Body>
          <Muted style={{ marginTop: 6 }}>
            Only alerts that mention money are read, on this phone. Only the payment details are synced, never the message.
          </Muted>
          <Button label="Turn on bank SMS alerts" onPress={() => { setSmsAlerts(true); setSms(true); }} />
        </Card>
      )}

      {UpiListener && sms && !reminder && !hideReminderCard && (
        <Card>
          <Title>Catch payments with no alert</Title>
          <Body>
            Banks don't send an SMS for every payment. We can remind you to add one if you leave a UPI app and no alert arrives within a minute.
          </Body>
          <Button label="Turn on the reminder" onPress={() => void setPaidReminder(true).then(setReminder)} />
          <Button kind="secondary" label="Not now" onPress={() => {
            Storage.setItemSync('reminder_card_hidden', '1');
            setHideReminderCard(true);
          }} />
        </Card>
      )}

      <Card>
        <Title>Spending limits</Title>
        {overall.length === 0 && (
          <>
            <Muted>Set a daily limit to get cooling-off nudges before you pay.</Muted>
            <Button label="Set limits" onPress={() => router.push('/settings')} />
          </>
        )}
        {overall.map((b) => (
          <Gauge key={b.budget_id} label={LABEL[b.period]} spent={b.spent} limit={b.limit}
            threshold={b.alert_threshold_pct} />
        ))}
        {status?.budgets.filter((b) => b.category).map((b) => (
          <Gauge key={b.budget_id} label={`${b.category} · ${LABEL[b.period].toLowerCase()}`}
            spent={b.spent} limit={b.limit} threshold={b.alert_threshold_pct} />
        ))}
      </Card>

      <Card>
        <Title>Where the money leaks</Title>
        {leaks.length === 0 && <Muted>No repeat spending patterns in the last 30 days yet.</Muted>}
        {leaks.map((l) => (
          <View key={l.label} style={{ marginBottom: 10 }}>
            <Body>{l.headline}</Body>
          </View>
        ))}
        {leaks.length > 0 && !sub?.premium && (
          <Button kind="secondary" label="See cheaper alternatives" onPress={() => router.push('/paywall')} />
        )}
      </Card>

      {dues.length > 0 && (
        <Card>
          <Title>Coming up</Title>
          {dues.map((d) => (
            <View key={d.name} style={{ flexDirection: 'row', justifyContent: 'space-between', paddingVertical: 4 }}>
              <Body>{d.name}</Body>
              <Muted>{inr(d.amount)} · {d.days_until_due === 0 ? 'today' : `in ${d.days_until_due}d`}</Muted>
            </View>
          ))}
        </Card>
      )}

      <View style={{ flexDirection: 'row', gap: 12 }}>
        <View style={{ flex: 1 }}><Link href="/add" asChild><Button label="Add expense" onPress={() => {}} /></Link></View>
        <View style={{ flex: 1 }}><Link href="/settings" asChild><Button kind="secondary" label="Settings" onPress={() => {}} /></Link></View>
      </View>
    </ScrollView>
  );
}
