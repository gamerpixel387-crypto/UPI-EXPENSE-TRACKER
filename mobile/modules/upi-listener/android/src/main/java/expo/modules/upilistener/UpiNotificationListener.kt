package expo.modules.upilistener

import android.app.Notification
import android.os.Bundle
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.RemoteViews
import android.widget.TextView
import org.json.JSONObject

/**
 * Receives notifications from UPI and bank apps (and SMS apps, if the user opts
 * in). Only the title/text of watched packages are read; everything else is
 * ignored without being stored. Parsing happens in JS (src/ingestion/parser.ts).
 *
 * The system keeps this service bound while notification access is granted,
 * so it also hosts the UPI-app launch watcher for the cooling-off nudge.
 */
class UpiNotificationListener : NotificationListenerService() {
  private var watcher: AppLaunchWatcher? = null

  override fun onListenerConnected() {
    super.onListenerConnected()
    watcher = AppLaunchWatcher(applicationContext).also { it.start() }
  }

  override fun onListenerDisconnected() {
    watcher?.stop()
    watcher = null
    super.onListenerDisconnected()
  }

  override fun onDestroy() {
    watcher?.stop()
    watcher = null
    super.onDestroy()
  }

  /** The newest message of a conversation, or the newest line of an inbox-style notification. */
  private fun conversationText(extras: Bundle): String? {
    @Suppress("DEPRECATION")
    val last = extras.getParcelableArray(Notification.EXTRA_MESSAGES)?.lastOrNull() as? Bundle
    return last?.getCharSequence("text")?.toString()
      ?: extras.getCharSequenceArray(Notification.EXTRA_TEXT_LINES)?.lastOrNull()?.toString()
  }

  /**
   * Text of a custom-layout notification. Such apps draw their own card and may
   * leave the standard title/text fields empty or generic.
   */
  @Suppress("DEPRECATION") // still the only place these layouts are exposed
  private fun customLayoutText(n: Notification): String? =
    listOfNotNull(n.bigContentView, n.contentView, n.headsUpContentView)
      .map { layoutText(it) }
      .firstOrNull { Store.mentionsMoney(it) }

  private fun layoutText(views: RemoteViews): String = try {
    val out = mutableListOf<String>()
    collectText(views.apply(applicationContext, FrameLayout(applicationContext)), out)
    out.joinToString(" . ")
  } catch (_: Exception) {
    "" // another app's layout may use resources we cannot load
  }

  private fun collectText(v: View, out: MutableList<String>) {
    if (v.visibility != View.VISIBLE) return
    if (v is TextView) v.text?.toString()?.trim()?.takeIf { it.isNotEmpty() }?.let { out.add(it) }
    if (v is ViewGroup) for (i in 0 until v.childCount) collectText(v.getChildAt(i), out)
  }

  override fun onNotificationPosted(sbn: StatusBarNotification) {
    val pkg = sbn.packageName ?: return
    if (Store.isTrackingStopped(applicationContext)) return
    val fromSms = !Store.isPaymentApp(pkg)
    if (fromSms && !Store.isWatchedSmsApp(applicationContext, pkg)) return
    val n = sbn.notification ?: return
    val extras = n.extras
    val title = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString() ?: ""
    val text = extras.getCharSequence(Notification.EXTRA_TEXT)?.toString() ?: ""
    var bigText = extras.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString() ?: ""
    // Some SMS apps put the message only in the conversation, inbox-style or custom-layout parts.
    if (!Store.mentionsMoney("$title $text $bigText")) {
      (conversationText(extras)?.takeIf { Store.mentionsMoney(it) } ?: customLayoutText(n))?.let { bigText = it }
    }
    val outcome = when {
      // Group summaries repeat their children's content.
      n.flags and Notification.FLAG_GROUP_SUMMARY != 0 -> "skipped: group summary"
      fromSms && !Store.mentionsMoney("$title $text $bigText") -> "skipped: no money"
      else -> "queued"
    }
    Store.trace(applicationContext, pkg, n.channelId, sbn.postTime, outcome, listOf(title, text, bigText))
    if (outcome != "queued") return
    if (Store.looksLikePayment("$title $text $bigText")) {
      Store.markPaymentAlert(applicationContext)
      PaidReminder.cancel(applicationContext)
    }

    val item = JSONObject()
      .put("packageName", pkg)
      .put("title", title)
      .put("text", text)
      .put("bigText", bigText)
      .put("postedAt", sbn.postTime)
      .put("key", sbn.key)
      .put("fromSms", fromSms)

    // Always queue first, then ping JS to drain: if the JS runtime is paused in
    // the background, a pushed event could be lost but a queued item cannot.
    Store.enqueue(applicationContext, item)
    UpiListenerModule.liveListener?.invoke()
  }
}
