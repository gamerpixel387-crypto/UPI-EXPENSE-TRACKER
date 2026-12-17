import { router, useLocalSearchParams } from 'expo-router';
import { useRef, useState } from 'react';
import { ScrollView, TextInput, View } from 'react-native';

import { Button, Card, Muted, useTheme } from '../components/ui';
import { newClientId } from '../ingestion/dedup';
import { api } from '../lib/api';

const CATEGORIES = ['Food & Dining', 'Commute/Fuel', 'Groceries', 'Bills & Utilities',
  'Shopping/Impulse', 'EMI/Loans', 'Transfers', 'Other'];

/** When opened from the "Just paid?" reminder, the time of that payment; otherwise now. */
function paidAt(at: string | undefined): Date {
  const ms = Number(at);
  return ms > Date.now() - 86_400_000 && ms <= Date.now() ? new Date(ms) : new Date();
}

/** Manual quick entry: cash, iOS, or anything the listener missed. */
export default function AddExpense() {
  const t = useTheme();
  const { at } = useLocalSearchParams<{ at?: string }>();
  const [amount, setAmount] = useState('');
  const [merchant, setMerchant] = useState('');
  const [category, setCategory] = useState<string | undefined>();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const attempt = useRef({ form: '', id: '' });

  const valid = Number(amount) > 0;

  async function save() {
    // Saving the same thing again after an error repeats the id: the first try may have worked.
    const form = JSON.stringify([amount, merchant, category]);
    if (attempt.current.form !== form) attempt.current = { form, id: newClientId() };
    setBusy(true);
    setError(null);
    try {
      await api.addTransaction({
        client_id: attempt.current.id,
        amount: Number(amount).toFixed(2), type: 'DEBIT', merchant_name: merchant || undefined,
        category, timestamp: paidAt(at).toISOString(), source: 'MANUAL',
      });
      if (router.canGoBack()) router.back();
      else router.replace('/');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save.');
      setBusy(false);
    }
  }

  const input = { color: t.text, borderColor: t.line, borderWidth: 1, borderRadius: 12, padding: 12, marginBottom: 10 };

  return (
    <ScrollView contentContainerStyle={{ padding: 16 }}>
      <Card>
        <TextInput autoFocus value={amount} onChangeText={setAmount} keyboardType="decimal-pad"
          placeholder="Amount (₹)" placeholderTextColor={t.muted} style={[input, { fontSize: 24 }]} />
        <TextInput value={merchant} onChangeText={setMerchant} placeholder="Paid to (optional)"
          placeholderTextColor={t.muted} style={input} />
        <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 8 }}>
          {CATEGORIES.map((c) => (
            <View key={c}>
              <Button kind={category === c ? 'primary' : 'secondary'} label={c}
                onPress={() => setCategory(category === c ? undefined : c)} />
            </View>
          ))}
        </View>
        <Muted style={{ marginTop: 8 }}>Leave the category empty to have it detected from the payee.</Muted>
        {error && <Muted style={{ color: t.danger }}>{error}</Muted>}
        <Button label={busy ? 'Saving…' : 'Save'} disabled={!valid || busy} onPress={save} />
      </Card>
    </ScrollView>
  );
}
