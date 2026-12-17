import { test } from 'node:test';
import assert from 'node:assert/strict';

import { HISTORY_MS, LocalDeduper, SETTLE_MS, newClientId } from '../dedup.ts';
import type { ParsedTxn } from '../parser.ts';

const T = Date.UTC(2026, 11, 14, 8, 5);
const gpay = (over: Partial<ParsedTxn> = {}): ParsedTxn =>
  ({ amount: 349, type: 'DEBIT', merchantName: 'Swiggy', timestamp: T, sourceApp: 'Google Pay', ...over });
const bank = (over: Partial<ParsedTxn> = {}): ParsedTxn =>
  ({ amount: 349, type: 'DEBIT', upiVpa: 'swiggy@icici', upiRef: '412345678901', accountLast4: '1234',
    timestamp: T + 4000, sourceApp: 'Messages', ...over });

test('UPI app + bank alert for one payment become one enriched record', () => {
  const d = new LocalDeduper();
  assert.equal(d.offer(gpay(), T), 'new');
  assert.equal(d.offer(bank(), T + 4000), 'merged');
  assert.deepEqual(d.ready(T + 10_000), []); // still settling
  const [t] = d.ready(T + SETTLE_MS);
  assert.equal(t.merchantName, 'Swiggy');
  assert.equal(t.upiRef, '412345678901');
  assert.equal(t.accountLast4, '1234');
});

test('identical repost from the same app is a duplicate', () => {
  const d = new LocalDeduper();
  d.offer(gpay(), T);
  assert.equal(d.offer(gpay({ timestamp: T + 2000 }), T + 2000), 'duplicate');
  assert.equal(d.ready(T + SETTLE_MS).length, 1);
});

test('two real identical payments from the same app stay separate', () => {
  const d = new LocalDeduper();
  d.offer(gpay({ amount: 20, merchantName: 'Chai Point' }), T);
  assert.equal(d.offer(gpay({ amount: 20, merchantName: 'Chai Point', timestamp: T + 60_000 }), T + 60_000), 'new');
  assert.equal(d.ready(T + 60_000 + SETTLE_MS).length, 2);
});

test('different refs, amounts, directions or accounts never merge', () => {
  const d = new LocalDeduper();
  d.offer(bank(), T);
  assert.equal(d.offer(bank({ upiRef: '412345678999', sourceApp: 'HDFC Bank' }), T), 'new');
  assert.equal(d.offer(gpay({ amount: 350 }), T), 'new');
  assert.equal(d.offer(gpay({ type: 'CREDIT' }), T), 'new');
  assert.equal(d.offer(bank({ upiRef: undefined, accountLast4: '9999', sourceApp: 'Axis Mobile' }), T), 'new');
});

test('cross-app matches only inside the 3-minute window', () => {
  const d = new LocalDeduper();
  d.offer(gpay(), T);
  assert.equal(d.offer(bank({ timestamp: T + 4 * 60_000 }), T + 4 * 60_000), 'new');
});

test('same ref matches regardless of time, and late repeats after sending are dropped', () => {
  const d = new LocalDeduper();
  d.offer(bank(), T);
  const [t] = d.ready(T + SETTLE_MS);
  d.markSent(t);
  assert.equal(d.offer(bank({ sourceApp: 'HDFC Bank', timestamp: T + 10 * 60_000 }), T + 10 * 60_000), 'duplicate');
  assert.deepEqual(d.ready(T + 11 * 60_000), []);
});

test('closest candidate absorbs the duplicate', () => {
  const d = new LocalDeduper();
  // Two real payments from the same app 100s apart, then one bank alert.
  d.offer(gpay({ merchantName: 'A', timestamp: T - 100_000 }), T - 100_000);
  assert.equal(d.offer(gpay({ merchantName: 'B', timestamp: T }), T), 'new');
  d.offer(bank({ timestamp: T + 1000 }), T + 1000);
  const ready = d.ready(T + 1000 + SETTLE_MS);
  assert.equal(ready.find((x) => x.merchantName === 'B')?.upiRef, '412345678901');
  assert.equal(ready.find((x) => x.merchantName === 'A')?.upiRef, undefined);
});

test('history is pruned after sending', () => {
  const d = new LocalDeduper();
  d.offer(bank(), T);
  d.markSent(d.ready(T + SETTLE_MS)[0]);
  d.offer(gpay({ amount: 1 }), T + HISTORY_MS + 1);
  assert.equal(d.snapshot().length, 1);
});

test('restores from a snapshot', () => {
  const a = new LocalDeduper();
  a.offer(gpay(), T);
  const b = new LocalDeduper(JSON.parse(JSON.stringify(a.snapshot())));
  assert.equal(b.offer(bank(), T + 4000), 'merged');
});

test('an app updating its own notification is one payment, a new notification is another', () => {
  const d = new LocalDeduper();
  const first = { merchantName: undefined, sourceApp: 'Truecaller', notificationKey: 'k1' };
  assert.equal(d.offer(gpay(first), T), 'new');
  assert.equal(d.offer(gpay({ ...first, merchantName: 'Swiggy', timestamp: T + 80 }), T + 80), 'merged');
  assert.equal(d.offer(gpay({ ...first, merchantName: 'Zomato', notificationKey: 'k2', timestamp: T + 5000 }), T + 5000), 'new');
});

test('a payment made while the app was closed is ready as soon as it is drained', () => {
  const d = new LocalDeduper();
  const opened = T + 60_000;
  d.offer(gpay(), opened);
  assert.equal(d.ready(opened).length, 1);
});

test('hasUnsent stays true until every payment is sent', () => {
  const d = new LocalDeduper();
  assert.equal(d.hasUnsent(), false);
  d.offer(gpay(), T);
  assert.deepEqual(d.ready(T + 10_000), []); // a flush now sends nothing...
  assert.equal(d.hasUnsent(), true); // ...but must be retried
  d.markSent(d.ready(T + SETTLE_MS)[0]);
  assert.equal(d.hasUnsent(), false);
});

test('a payment keeps its id for every retry, also after the app was closed', () => {
  const a = new LocalDeduper();
  a.offer(gpay(), T);
  const [first] = a.ready(T + SETTLE_MS); // sent, but the answer never came
  const id = first.clientId;
  assert.match(id, /^[A-Za-z0-9-]{16,64}$/); // what the server accepts
  const b = new LocalDeduper(JSON.parse(JSON.stringify(a.snapshot())));
  b.offer(bank(), T + SETTLE_MS + 1000); // the bank alert adds its details meanwhile
  const [again] = b.ready(T + SETTLE_MS + 1000);
  assert.equal(again.clientId, id);
  assert.equal(again.upiRef, '412345678901');
});

test('different payments get different ids', () => {
  const d = new LocalDeduper();
  d.offer(gpay({ amount: 20 }), T);
  d.offer(gpay({ amount: 20, timestamp: T + 60_000 }), T + 60_000);
  assert.equal(new Set(d.ready(T + 60_000 + SETTLE_MS).map((t) => t.clientId)).size, 2);
  assert.equal(new Set(Array.from({ length: 20_000 }, newClientId)).size, 20_000);
});

test('payments queued by an older app version get an id that then stays', () => {
  const old = [{ txn: gpay(), sources: ['Google Pay'], fingerprints: ['x'], firstSeen: T, sent: false }];
  const d = new LocalDeduper(old as never);
  const id = d.ready(T + SETTLE_MS)[0].clientId;
  assert.ok(id);
  assert.equal(new LocalDeduper(JSON.parse(JSON.stringify(d.snapshot()))).ready(T + SETTLE_MS)[0].clientId, id);
});
