package expo.modules.upilistener

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build

/** "Just paid? Add it": covers payments that neither the UPI app nor the bank announces. */
object PaidReminder {
  private const val CHANNEL = "paid_reminder"
  private const val ID = 4101
  private const val EXPIRES_MS = 3 * 60 * 60_000L

  private fun manager(ctx: Context) =
    ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

  fun isOn(ctx: Context): Boolean =
    Store.reminderEnabled(ctx) && manager(ctx).areNotificationsEnabled()

  fun onVisitFinished(ctx: Context, visit: PayVisitTracker.Visit) {
    if (Store.lastPaymentAlertAt(ctx) >= visit.startedAt) return
    val nm = manager(ctx)
    val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
      nm.createNotificationChannel(
        NotificationChannel(CHANNEL, "Payment reminders", NotificationManager.IMPORTANCE_DEFAULT))
      Notification.Builder(ctx, CHANNEL)
    } else {
      @Suppress("DEPRECATION")
      Notification.Builder(ctx)
    }
    // Carry the time of the visit: a late bank alert then merges with the manual entry.
    val open = Intent(Intent.ACTION_VIEW, Uri.parse("upitracker://add?at=${visit.leftAt}"))
      .setPackage(ctx.packageName)
      .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    nm.notify(ID, builder
      .setSmallIcon(android.R.drawable.ic_menu_edit)
      .setContentTitle("Just paid? Add it")
      .setContentText("No payment alert came through. Tap to add the amount.")
      .setContentIntent(PendingIntent.getActivity(ctx, ID, open,
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE))
      .setAutoCancel(true)
      .apply { if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) setTimeoutAfter(EXPIRES_MS) }
      .build())
  }

  fun cancel(ctx: Context) = manager(ctx).cancel(ID)
}
