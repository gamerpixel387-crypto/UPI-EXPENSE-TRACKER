/** "Just paid? Add it" reminder after a UPI app visit with no payment alert. */
import { PermissionsAndroid, Platform } from 'react-native';

import { UpiListener } from '../../modules/upi-listener';

export function paidReminderOn(): boolean {
  return UpiListener?.isPaidReminderOn() ?? false;
}

/** Returns whether the reminder is on afterwards. */
export async function setPaidReminder(on: boolean): Promise<boolean> {
  if (!UpiListener) return false;
  if (on && Platform.OS === 'android' && Platform.Version >= 33) {
    const result = await PermissionsAndroid.request(PermissionsAndroid.PERMISSIONS.POST_NOTIFICATIONS);
    if (result === PermissionsAndroid.RESULTS.NEVER_ASK_AGAIN) UpiListener.openAppNotificationSettings();
  }
  UpiListener.setPaidReminderEnabled(on);
  return paidReminderOn();
}
