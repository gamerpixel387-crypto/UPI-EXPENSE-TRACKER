/**
 * Who is signed in on this phone. The token lives in encrypted storage (Android
 * Keystore) and is left out of Google backups; anyone holding it can read the account.
 */
import * as SecureStore from 'expo-secure-store';
import Storage from 'expo-sqlite/kv-store';
import { useSyncExternalStore } from 'react';

import { UpiListener } from '../../modules/upi-listener';

const TOKEN_KEY = 'session_token';
const LAST_USER_KEY = 'user_id';

function read(): string | null {
  try {
    return SecureStore.getItem(TOKEN_KEY);
  } catch {
    return null; // unreadable, e.g. the phone's keys were reset: sign in again
  }
}

let token = read();
const listeners = new Set<() => void>();

function set(next: string | null) {
  token = next;
  listeners.forEach((fn) => fn());
}

export const getToken = (): string | null => token;

export function useSignedIn(): boolean {
  return useSyncExternalStore((fn) => {
    listeners.add(fn);
    return () => { listeners.delete(fn); };
  }, () => token !== null);
}

/** True if this phone last belonged to a different account. */
export function isNewOwner(userId: number): boolean {
  const last = Storage.getItemSync(LAST_USER_KEY);
  return last !== null && last !== String(userId);
}

export function startSession(newToken: string, userId: number): void {
  SecureStore.setItem(TOKEN_KEY, newToken);
  Storage.setItemSync(LAST_USER_KEY, String(userId));
  UpiListener?.resumeTracking(); // stopped if an account was deleted on this phone
  set(newToken);
}

/** After deleting the account. Whoever signs in next counts as a new owner. */
export function forgetLastUser(): void {
  Storage.setItemSync(LAST_USER_KEY, 'deleted');
}

let erase: (() => Promise<void>) | null = null;
let erasing: Promise<void> | null = null;

/** What to do when the server says the account is gone. Set by erase.ts, which can't be imported here. */
export function onAccountDeleted(work: () => Promise<void>): void {
  erase = work;
}

/** The account is gone: erase this phone's copy and sign out. Several requests may find out at once. */
export function accountDeleted(): Promise<void> {
  erasing ??= (async () => {
    try {
      await erase?.();
    } finally {
      await endSession();
      erasing = null;
    }
  })();
  return erasing;
}

/** Forget the token. The root layout then shows the sign-in screen. */
export async function endSession(): Promise<void> {
  set(null);
  await SecureStore.deleteItemAsync(TOKEN_KEY);
}
