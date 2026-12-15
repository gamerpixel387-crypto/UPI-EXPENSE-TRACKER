/**
 * On-device deduplication of parsed notifications.
 *
 * One UPI payment usually produces 2-3 notifications within seconds: the UPI
 * app ("₹349 paid to Swiggy"), the bank app or SMS ("Rs.349 debited from A/c
 * XX1234 ... UPI Ref 412345678901"), sometimes a repost when the notification
 * updates. The server only fuzzily merges *across* sources (notification vs
 * Account Aggregator), so the phone must send each payment exactly once.
 *
 * Every parsed transaction waits in a short settle buffer (SETTLE_MS). Reports
 * of the same payment that arrive meanwhile are merged into it (picking up the
 * UPI ref, account and VPA the bank alert has and the UPI app lacks). After the
 * buffer drains, the entry stays in history for HISTORY_MS so late repeats are
 * dropped.
 *
 * Same payment = same ref; or, with no conflicting ref/account, same amount and
 * direction within MATCH_WINDOW_MS from a *different* source app (or the exact
 * same text from the same app). Two genuine ₹20 payments from the same app a
 * minute apart therefore stay separate (an identical repost must land within
 * REPOST_MS).
 */

import type { ParsedTxn } from './parser';

export const SETTLE_MS = 20_000;
export const MATCH_WINDOW_MS = 3 * 60_000;
export const HISTORY_MS = 30 * 60_000;
// Android reposts a notification when it updates; a real repeat payment takes longer.
export const REPOST_MS = 15_000;

export interface Entry {
  txn: ParsedTxn;
  sources: string[];
  fingerprints: string[];
  firstSeen: number;
  sent: boolean;
}

export type OfferResult = 'new' | 'merged' | 'duplicate';

export function fingerprint(t: ParsedTxn): string {
  return [t.sourceApp, t.type, t.amount.toFixed(2), t.upiRef ?? '', t.merchantName ?? '',
    t.upiVpa ?? '', t.accountLast4 ?? ''].join('|');
}

function conflicts(a?: string, b?: string): boolean {
  return a !== undefined && b !== undefined && a !== b;
}

export class LocalDeduper {
  private entries: Entry[] = [];

  constructor(initial: Entry[] = []) {
    this.entries = initial;
  }

  private matches(e: Entry, t: ParsedTxn, fp: string): boolean {
    if (e.txn.type !== t.type || e.txn.amount !== t.amount) return false;
    if (e.txn.upiRef && t.upiRef) return e.txn.upiRef === t.upiRef;
    if (Math.abs(e.txn.timestamp - t.timestamp) > MATCH_WINDOW_MS) return false;
    if (conflicts(e.txn.accountLast4, t.accountLast4)) return false;
    // The app updated its own notification, perhaps adding the payee.
    if (t.notificationKey && t.notificationKey === e.txn.notificationKey
      && Math.abs(e.txn.timestamp - t.timestamp) <= REPOST_MS) return true;
    if (e.fingerprints.includes(fp)) {
      return Math.abs(e.txn.timestamp - t.timestamp) <= REPOST_MS; // identical repost
    }
    return !e.sources.includes(t.sourceApp);
  }

  /** Offer a parsed transaction. `now` is the wall clock (ms). */
  offer(t: ParsedTxn, now: number): OfferResult {
    this.prune(now);
    const fp = fingerprint(t);
    const candidates = this.entries.filter((e) => this.matches(e, t, fp));
    if (candidates.length === 0) {
      this.entries.push({ txn: { ...t }, sources: [t.sourceApp], fingerprints: [fp],
        firstSeen: now, sent: false });
      return 'new';
    }
    const target = candidates.reduce((best, e) =>
      Math.abs(e.txn.timestamp - t.timestamp) < Math.abs(best.txn.timestamp - t.timestamp) ? e : best);
    if (!target.fingerprints.includes(fp)) target.fingerprints.push(fp);
    if (!target.sources.includes(t.sourceApp)) target.sources.push(t.sourceApp);
    if (target.sent) return 'duplicate';

    let changed = false;
    for (const key of ['upiRef', 'upiVpa', 'accountLast4', 'merchantName'] as const) {
      if (t[key] && !target.txn[key]) {
        target.txn[key] = t[key];
        changed = true;
      }
    }
    return changed ? 'merged' : 'duplicate';
  }

  /**
   * Transactions whose settle window has passed and that are not yet sent. Counted
   * from when the alert was posted, so payments made while the app was closed are
   * ready at once: every report of them was drained in the same batch.
   */
  ready(now: number): ParsedTxn[] {
    return this.entries.filter((e) => !e.sent && now - Math.min(e.firstSeen, e.txn.timestamp) >= SETTLE_MS).map((e) => e.txn);
  }

  /** True while anything is still settling or waiting to be sent. */
  hasUnsent(): boolean {
    return this.entries.some((e) => !e.sent);
  }

  markSent(t: ParsedTxn): void {
    const e = this.entries.find((x) => x.txn === t);
    if (e) e.sent = true;
  }

  private prune(now: number): void {
    this.entries = this.entries.filter((e) => !e.sent || now - e.firstSeen < HISTORY_MS);
  }

  snapshot(): Entry[] {
    return this.entries;
  }
}
