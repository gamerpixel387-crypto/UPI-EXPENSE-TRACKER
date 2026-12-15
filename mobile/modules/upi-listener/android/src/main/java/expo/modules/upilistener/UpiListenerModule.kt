package expo.modules.upilistener

import android.app.AppOpsManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Process
import android.provider.Settings
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

class UpiListenerModule : Module() {
  companion object {
    /** Set while the JS module is alive; the service pings it after queueing. */
    @Volatile
    var liveListener: (() -> Unit)? = null
  }

  private val ctx: Context
    get() = appContext.reactContext ?: throw IllegalStateException("React context unavailable")

  private fun openSettings(intent: Intent) {
    ctx.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
  }

  override fun definition() = ModuleDefinition {
    Name("UpiListener")

    Events("onPendingNotifications")

    OnCreate {
      liveListener = { sendEvent("onPendingNotifications", mapOf<String, Any?>()) }
    }

    OnDestroy {
      liveListener = null
    }

    // --- notification access ---
    Function("isNotificationAccessGranted") {
      val flat = Settings.Secure.getString(ctx.contentResolver, "enabled_notification_listeners") ?: ""
      val me = ComponentName(ctx, UpiNotificationListener::class.java).flattenToString()
      flat.split(":").any { it == me }
    }

    Function("openNotificationAccessSettings") {
      openSettings(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
    }

    // --- overlay ---
    Function("canDrawOverlays") { Settings.canDrawOverlays(ctx) }

    Function("openOverlaySettings") {
      openSettings(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
        Uri.parse("package:${ctx.packageName}")))
    }

    // --- usage access (to see a UPI app opening) ---
    Function("hasUsageAccess") {
      val ops = ctx.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
      val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
        ops.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.packageName)
      } else {
        @Suppress("DEPRECATION")
        ops.checkOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), ctx.packageName)
      }
      mode == AppOpsManager.MODE_ALLOWED
    }

    Function("openUsageAccessSettings") {
      openSettings(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))
    }

    // --- data ---
    Function("drainPending") { Store.drain(ctx) }

    Function("stopTracking") {
      Store.stopTracking(ctx)
      PaidReminder.cancel(ctx)
    }

    Function("resumeTracking") { Store.resumeTracking(ctx) }

    Function("setSmsAppsEnabled") { enabled: Boolean -> Store.setSmsEnabled(ctx, enabled) }

    Function("setNudgeState") { state: Map<String, Any?> -> Store.setNudge(ctx, state) }

    // --- "Just paid?" reminder ---
    Function("isPaidReminderOn") { PaidReminder.isOn(ctx) }

    Function("setPaidReminderEnabled") { enabled: Boolean ->
      Store.setReminderEnabled(ctx, enabled)
      if (!enabled) PaidReminder.cancel(ctx)
    }

    Function("openAppNotificationSettings") {
      openSettings(Intent("android.settings.APP_NOTIFICATION_SETTINGS")
        .putExtra("android.provider.extra.APP_PACKAGE", ctx.packageName))
    }

    Function("previewNudge") { message: String ->
      if (Settings.canDrawOverlays(ctx)) NudgeOverlay.show(ctx.applicationContext, message, 5)
    }
  }
}
