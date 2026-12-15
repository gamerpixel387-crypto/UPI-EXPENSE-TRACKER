import { Platform } from 'react-native';
import { NativeModule, requireOptionalNativeModule } from 'expo';

export interface RawNotificationEvent {
  packageName: string;
  title: string;
  text: string;
  bigText: string;
  postedAt: number;
  /** Android's id for the notification: the same when an app updates it. */
  key: string;
  /** Came from the user's SMS app rather than a UPI or bank app. */
  fromSms: boolean;
}

export interface NudgeState {
  enabled: boolean;
  shouldNudge: boolean;
  /** IST day (YYYY-MM-DD) this decision is for; ignored on any other day. */
  istDate: string;
  message: string;
  pauseSeconds: number;
}

type Events = {
  onPendingNotifications(): void;
};

declare class UpiListenerModule extends NativeModule<Events> {
  isNotificationAccessGranted(): boolean;
  openNotificationAccessSettings(): void;
  canDrawOverlays(): boolean;
  openOverlaySettings(): void;
  hasUsageAccess(): boolean;
  openUsageAccessSettings(): void;
  drainPending(): RawNotificationEvent[];
  /** Erase everything stored natively and ignore all alerts until resumeTracking(). */
  stopTracking(): void;
  resumeTracking(): void;
  setSmsAppsEnabled(enabled: boolean): void;
  setNudgeState(state: NudgeState): void;
  isPaidReminderOn(): boolean;
  setPaidReminderEnabled(enabled: boolean): void;
  openAppNotificationSettings(): void;
  previewNudge(message: string): void;
}

/** Null on iOS/web and in Expo Go: the app falls back to manual + AA entry. */
export const UpiListener: UpiListenerModule | null =
  Platform.OS === 'android' ? requireOptionalNativeModule<UpiListenerModule>('UpiListener') : null;
