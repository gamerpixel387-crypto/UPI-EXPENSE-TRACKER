/**
 * Glue between the native notification queue and the backend:
 * native queue -> parse (on device) -> local dedup/settle -> POST /transactions.
 */
import Storage from 'expo-sqlite/kv-store';

import { UpiListener } from '../../modules/upi-listener';
import { api, type TxnIn } from '../lib/api';
import { getToken } from '../lib/session';
import { LocalDeduper, SETTLE_MS, type Entry, type TrackedTxn } from './dedup';
import { parseNotification } from './parser';

const SNAPSHOT_KEY = 'dedup_snapshot';

function load(): LocalDeduper {
  try {
    const raw = Storage.getItemSync(SNAPSHOT_KEY);
    return new LocalDeduper(raw ? (JSON.parse(raw) as Entry[]) : []);
  } catch {
    return new LocalDeduper();
  }
}

let deduper = load();
const syncedListeners = new Set<() => void>();

/** Called after tracked payments reach the server, so open screens can refresh. */
export function onSynced(fn: () => void): () => void {
  syncedListeners.add(fn);
  return () => { syncedListeners.delete(fn); };
}

let flushTimer: ReturnType<typeof setTimeout> | null = null;

function persist() {
  Storage.setItemSync(SNAPSHOT_KEY, JSON.stringify(deduper.snapshot()));
}

function toApi(t: TrackedTxn): TxnIn {
  return {
    client_id: t.clientId,
    amount: t.amount.toFixed(2),
    type: t.type,
    merchant_name: t.merchantName,
    upi_vpa: t.upiVpa,
    upi_ref: t.upiRef,
    bank_account_last4: t.accountLast4,
    timestamp: new Date(t.timestamp).toISOString(),
    source: 'NOTIFICATION',
  };
}

/** Pull queued notifications from the native side and offer them to the deduper. */
export function drainNative(now = Date.now()): number {
  if (!UpiListener) return 0;
  let added = 0;
  for (const raw of UpiListener.drainPending()) {
    const parsed = parseNotification(raw);
    if (parsed && deduper.offer(parsed, now) === 'new') added++;
  }
  persist();
  scheduleFlush();
  return added;
}

/** Bank alerts from the SMS app. Off until the user opts in. */
export function smsAlertsEnabled(): boolean {
  return Storage.getItemSync('sms_enabled') === '1';
}

export function setSmsAlerts(on: boolean): void {
  Storage.setItemSync('sms_enabled', on ? '1' : '0');
  UpiListener?.setSmsAppsEnabled(on);
}

function scheduleFlush() {
  if (flushTimer) return;
  flushTimer = setTimeout(() => {
    flushTimer = null;
    void flush().then((sent) => { if (sent > 0) syncedListeners.forEach((fn) => fn()); });
  }, SETTLE_MS + 500);
}

let inFlight: Promise<number> | null = null;

/**
 * Send settled transactions. Unsent ones stay queued and retry on next flush.
 * Callers overlap (app resume, dashboard load, timer), so they share one request:
 * two at once would record the same payment twice.
 */
export function flush(): Promise<number> {
  inFlight ??= send().finally(() => {
    inFlight = null;
    // Anything still settling, or that failed to send, needs another pass.
    if (deduper.hasUnsent()) scheduleFlush();
  });
  return inFlight;
}

/** Drop everything tracked on this phone. For when a different person signs in. */
export async function clearTracked(): Promise<void> {
  await inFlight;
  UpiListener?.drainPending();
  deduper = new LocalDeduper();
  persist();
}

async function send(): Promise<number> {
  if (!getToken()) return 0; // signed out: keep them for the next sign-in
  const ready = deduper.ready(Date.now());
  if (ready.length === 0) return 0;
  persist(); // the ids must outlive the app being closed before the answer comes
  try {
    await api.addTransactions(ready.map(toApi));
    ready.forEach((t) => deduper.markSent(t));
    persist();
    return ready.length;
  } catch {
    return 0; // offline, or the answer was lost: still unsent, so flush() schedules a retry
  }
}

export function startIngestion(onNew?: () => void): () => void {
  if (!UpiListener) return () => {};
  drainNative();
  const sub = UpiListener.addListener('onPendingNotifications', () => {
    if (drainNative() > 0) onNew?.();
  });
  return () => sub.remove();
}
