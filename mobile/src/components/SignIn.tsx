import { useEffect, useState } from 'react';
import { TextInput } from 'react-native';

import { clearTracked } from '../ingestion/sync';
import { api } from '../lib/api';
import { useAttempt } from '../lib/attempt';
import { isNewOwner, startSession } from '../lib/session';
import { Body, Button, Card, Muted, Title, useTheme } from './ui';

const CODE_LENGTH = 6;
const messageOf = (e: unknown) => (e instanceof Error ? e.message : 'Something went wrong. Please try again.');

/** Phone number, then the code sent to it. Signing up and signing in are the same steps. */
export function SignIn({ onDone }: { onDone: (isNew: boolean) => void }) {
  const t = useTheme();
  const [phone, setPhone] = useState('');
  const [code, setCode] = useState('');
  const [sent, setSent] = useState(false);
  const [testCode, setTestCode] = useState<string | null>(null);
  const [wait, setWait] = useState(0); // seconds until another code can be sent
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sending = useAttempt();
  const entering = useAttempt();

  useEffect(() => {
    if (wait <= 0) return;
    const timer = setTimeout(() => setWait(wait - 1), 1000);
    return () => clearTimeout(timer);
  }, [wait]);

  async function sendCode() {
    setBusy(true);
    setError(null);
    try {
      const r = await api.requestCode(phone, sending.idFor(phone));
      sending.done(); // "Send a new code" must really send one
      setTestCode(r.test_code ?? null);
      setWait(r.resend_after);
      setCode('');
      setSent(true);
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(false);
    }
  }

  async function verify(value: string) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.verifyCode(phone, value, entering.idFor(`${phone} ${value}`));
      // Payments waiting on this phone belong to whoever used it before.
      if (isNewOwner(r.user_id)) await clearTracked();
      startSession(r.token, r.user_id);
      onDone(r.is_new);
    } catch (e) {
      setError(messageOf(e));
      setCode('');
      setBusy(false);
    }
  }

  function onCode(value: string) {
    const digits = value.replace(/\D/g, '');
    setCode(digits);
    if (digits.length === CODE_LENGTH) void verify(digits);
  }

  const input = { color: t.text, borderColor: t.line, borderWidth: 1, borderRadius: 12, padding: 12, marginTop: 16 };

  if (!sent) {
    return (
      <Card>
        <Title>See where your UPI money goes</Title>
        <Body>We track UPI payments automatically and give you a short pause before impulse spends.</Body>
        <TextInput value={phone} onChangeText={setPhone} keyboardType="phone-pad" autoComplete="tel"
          placeholder="Mobile number" accessibilityLabel="Mobile number" placeholderTextColor={t.muted} style={input} />
        <Muted style={{ marginTop: 8 }}>We'll send a 6-digit code to this number.</Muted>
        {error && <Muted style={{ color: t.danger, marginTop: 8 }}>{error}</Muted>}
        <Button label={busy ? 'Sending…' : 'Send code'} disabled={busy || phone.replace(/\D/g, '').length < 10}
          onPress={sendCode} />
      </Card>
    );
  }

  return (
    <Card>
      <Title>Enter your code</Title>
      <Body>{testCode ? `Test mode: no SMS is sent. Type ${testCode} below.` : `We sent a 6-digit code to ${phone}.`}</Body>
      <TextInput value={code} onChangeText={onCode} keyboardType="number-pad" maxLength={CODE_LENGTH} autoFocus
        // No SMS in test mode, so the keyboard would offer an old code from some other message.
        autoComplete={testCode ? 'off' : 'sms-otp'} importantForAutofill={testCode ? 'no' : 'yes'}
        editable={!busy} textContentType="oneTimeCode" placeholder="6-digit code"
        accessibilityLabel="6-digit code" placeholderTextColor={t.muted}
        style={{ ...input, fontSize: 22, letterSpacing: 6, textAlign: 'center' }} />
      {error && <Muted style={{ color: t.danger, marginTop: 8 }}>{error}</Muted>}
      <Button label={busy ? 'Checking…' : 'Continue'} disabled={busy || code.length < CODE_LENGTH}
        onPress={() => verify(code)} />
      <Button kind="secondary" label={wait > 0 ? `Send a new code in ${wait}s` : 'Send a new code'}
        disabled={busy || wait > 0} onPress={sendCode} />
      <Button kind="secondary" label="Change number" disabled={busy}
        onPress={() => { setSent(false); setError(null); setTestCode(null); }} />
    </Card>
  );
}
