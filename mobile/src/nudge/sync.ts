/**
 * Pushes the server's nudge decision to the native watcher so the cooling-off
 * card can appear instantly when a UPI app opens, even with no network.
 */
import { UpiListener } from '../../modules/upi-listener';
import type { BudgetStatus } from '../lib/api';
import { getToken } from '../lib/session';

export const PAUSE_SECONDS = 5;

export function pushNudgeState(status: BudgetStatus, premium: boolean): void {
  if (!UpiListener || !getToken()) return;
  const n = status.nudge;
  UpiListener.setNudgeState({
    enabled: premium,
    shouldNudge: premium && n.should_nudge,
    istDate: status.ist_date,
    message: n.message ?? '',
    pauseSeconds: PAUSE_SECONDS,
  });
}

/** No pause screen while signed out: it would show the last person's budget. */
export function clearNudgeState(): void {
  UpiListener?.setNudgeState({ enabled: false, shouldNudge: false, istDate: '', message: '', pauseSeconds: PAUSE_SECONDS });
}

export function nudgePermissions() {
  if (!UpiListener) return { notifications: false, overlay: false, usage: false, supported: false };
  return {
    supported: true,
    notifications: UpiListener.isNotificationAccessGranted(),
    overlay: UpiListener.canDrawOverlays(),
    usage: UpiListener.hasUsageAccess(),
  };
}
