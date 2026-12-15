package expo.modules.upilistener

import android.content.Context
import android.content.pm.ApplicationInfo
import android.provider.Telephony
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * Small SharedPreferences-backed store shared by the listener service, the
 * launch watcher and the JS module. The service can run while the JS app is
 * dead, so notifications are queued here and drained by JS on next start.
 */
object Store {
  private const val PREFS = "upi_listener"
  private const val KEY_QUEUE = "pending"
  private const val KEY_NUDGE = "nudge"
  private const val KEY_SMS = "sms_enabled"
  private const val KEY_REMINDER = "paid_reminder"
  private const val KEY_VISIT_DONE = "last_visit_handled"
  private const val KEY_LAST_ALERT = "last_payment_alert"
  private const val KEY_STOPPED = "tracking_stopped"
  private const val MAX_QUEUE = 200

  val UPI_APPS = setOf(
    "com.google.android.apps.nbu.paisa.user",
    "com.phonepe.app",
    "net.one97.paytm",
    "in.org.npci.upiapp",
  )
  private val NOTIFICATION_SOURCES = UPI_APPS + setOf(
    "com.dreamplug.androidapp",
    "in.amazon.mShop.android.shopping",
    "com.snapwork.hdfc",
    "com.hdfcbank.payzapp",
    "com.sbi.lotusintouch",
    "com.sbi.upi",
    "com.csam.icici.bank.imobile",
    "com.axis.mobile",
    "com.msf.kbank.mobile",
  )
  private val SMS_APPS = setOf(
    "com.google.android.apps.messaging",
    "com.samsung.android.messaging",
    "com.truecaller",
  )

  private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

  // SMS apps also carry personal messages: only texts that mention money are kept.
  private val MONEY = Regex("(?:₹|\\brs\\.?|\\binr)\\s*\\d|\\b(?:debited|credited)\\b", RegexOption.IGNORE_CASE)

  fun isPaymentApp(pkg: String): Boolean = pkg in NOTIFICATION_SOURCES

  /** The SMS app, if the user opted in. People use many (Truecaller, OEM apps), so ask Android. */
  fun isWatchedSmsApp(ctx: Context, pkg: String): Boolean =
    prefs(ctx).getBoolean(KEY_SMS, false) &&
      (pkg in SMS_APPS || pkg == Telephony.Sms.getDefaultSmsPackage(ctx) || (pkg == TEST_SOURCE && isDebug(ctx)))

  // `adb shell cmd notification post` sends from this package: lets debug builds
  // test the whole path with a made-up bank alert.
  private const val TEST_SOURCE = "com.android.shell"

  private fun isDebug(ctx: Context): Boolean =
    ctx.applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0

  // Debug builds keep a short trace of watched notifications, because logcat is
  // overwritten within minutes. Never the content: every word outside this list
  // is masked to "x" and every digit to "0".
  private const val KEY_TRACE = "debug_trace"
  private const val MAX_TRACE = 30
  private val TEMPLATE_WORDS = setOf(
    "a", "ac", "account", "acct", "amount", "at", "autopay", "available", "avl", "bal", "balance", "bank",
    "by", "card", "credit", "credited", "debit", "debited", "due", "failed", "for", "from", "has", "in",
    "inr", "is", "mandate", "message", "messages", "money", "new", "no", "of", "on", "otp", "paid", "payment",
    "pending", "purchase", "received", "ref", "refno", "rs", "sent", "sms", "spent", "successful", "sensitive",
    "notification", "content", "hidden", "to", "transaction", "transferred", "trf", "txn", "upi", "via", "vpa",
    "was", "will", "with", "you", "your", "c",
  )
  private val WORD = Regex("\\p{L}+")

  private fun mask(text: String): String =
    WORD.replace(text) { if (it.value.lowercase(Locale.US) in TEMPLATE_WORDS) it.value else "x" }
      .replace(Regex("\\d"), "0")

  @Synchronized
  fun trace(ctx: Context, pkg: String, channel: String?, postedAt: Long, outcome: String, parts: List<String>) {
    if (!isDebug(ctx)) return
    val arr = JSONArray(prefs(ctx).getString(KEY_TRACE, "[]") ?: "[]")
    arr.put(JSONObject().put("pkg", pkg).put("channel", channel ?: "").put("at", postedAt)
      .put("outcome", outcome).put("shape", JSONArray(parts.map { mask(it) })))
    val kept = JSONArray()
    for (i in maxOf(0, arr.length() - MAX_TRACE) until arr.length()) kept.put(arr.get(i))
    prefs(ctx).edit().putString(KEY_TRACE, kept.toString()).apply()
  }

  private val PAID = Regex("\\b(?:debited|debit|paid|sent|spent|payment of|transferred)\\b", RegexOption.IGNORE_CASE)

  fun looksLikePayment(text: String): Boolean = mentionsMoney(text) && PAID.containsMatchIn(text)

  fun markPaymentAlert(ctx: Context) {
    prefs(ctx).edit().putLong(KEY_LAST_ALERT, System.currentTimeMillis()).apply()
  }

  fun lastPaymentAlertAt(ctx: Context): Long = prefs(ctx).getLong(KEY_LAST_ALERT, 0)

  /** When the last handled UPI app visit ended. Survives the process, so a restart never asks twice. */
  fun lastVisitHandled(ctx: Context): Long = prefs(ctx).getLong(KEY_VISIT_DONE, 0)

  fun setLastVisitHandled(ctx: Context, leftAt: Long) {
    prefs(ctx).edit().putLong(KEY_VISIT_DONE, leftAt).apply()
  }

  fun reminderEnabled(ctx: Context): Boolean = prefs(ctx).getBoolean(KEY_REMINDER, false)

  fun setReminderEnabled(ctx: Context, enabled: Boolean) {
    prefs(ctx).edit().putBoolean(KEY_REMINDER, enabled).apply()
  }

  fun mentionsMoney(text: String): Boolean = MONEY.containsMatchIn(text)

  fun setSmsEnabled(ctx: Context, enabled: Boolean) {
    prefs(ctx).edit().putBoolean(KEY_SMS, enabled).apply()
  }

  /**
   * After the account is deleted: erase all of the above and read no more alerts.
   * Android gives apps no way to hand back notification access, so this is our own switch.
   */
  @Synchronized
  fun stopTracking(ctx: Context) {
    prefs(ctx).edit().clear().putBoolean(KEY_STOPPED, true).apply()
  }

  fun resumeTracking(ctx: Context) {
    prefs(ctx).edit().remove(KEY_STOPPED).apply()
  }

  fun isTrackingStopped(ctx: Context): Boolean = prefs(ctx).getBoolean(KEY_STOPPED, false)

  @Synchronized
  fun enqueue(ctx: Context, item: JSONObject) {
    val arr = JSONArray(prefs(ctx).getString(KEY_QUEUE, "[]") ?: "[]")
    arr.put(item)
    val trimmed = JSONArray()
    val start = maxOf(0, arr.length() - MAX_QUEUE)
    for (i in start until arr.length()) trimmed.put(arr.get(i))
    prefs(ctx).edit().putString(KEY_QUEUE, trimmed.toString()).apply()
  }

  @Synchronized
  fun drain(ctx: Context): List<Map<String, Any?>> {
    val arr = JSONArray(prefs(ctx).getString(KEY_QUEUE, "[]") ?: "[]")
    prefs(ctx).edit().putString(KEY_QUEUE, "[]").apply()
    return (0 until arr.length()).map { toMap(arr.getJSONObject(it)) }
  }

  fun toMap(o: JSONObject): Map<String, Any?> = mapOf(
    "packageName" to o.optString("packageName"),
    "title" to o.optString("title"),
    "text" to o.optString("text"),
    "bigText" to o.optString("bigText"),
    "postedAt" to o.optLong("postedAt").toDouble(),
    "key" to o.optString("key"),
    "fromSms" to o.optBoolean("fromSms", false),
  )

  /** Nudge decision pushed from JS after each budget sync. */
  data class Nudge(
    val enabled: Boolean,
    val shouldNudge: Boolean,
    val message: String,
    val pauseSeconds: Int,
  )

  fun setNudge(ctx: Context, state: Map<String, Any?>) {
    val o = JSONObject()
    o.put("enabled", state["enabled"] as? Boolean ?: false)
    o.put("shouldNudge", state["shouldNudge"] as? Boolean ?: false)
    o.put("message", state["message"] as? String ?: "")
    o.put("istDate", state["istDate"] as? String ?: "")
    o.put("pauseSeconds", (state["pauseSeconds"] as? Number)?.toInt() ?: 5)
    prefs(ctx).edit().putString(KEY_NUDGE, o.toString()).apply()
  }

  /** Budgets reset at midnight IST, whatever time zone the phone is in. */
  private fun istToday(): String =
    SimpleDateFormat("yyyy-MM-dd", Locale.US)
      .apply { timeZone = TimeZone.getTimeZone("Asia/Kolkata") }
      .format(Date())

  /** The saved decision only holds for the IST day it was made on. */
  fun nudge(ctx: Context): Nudge {
    val o = JSONObject(prefs(ctx).getString(KEY_NUDGE, "{}") ?: "{}")
    return Nudge(
      o.optBoolean("enabled", false),
      o.optBoolean("shouldNudge", false) && o.optString("istDate") == istToday(),
      o.optString("message", ""),
      o.optInt("pauseSeconds", 5).coerceIn(1, 30),
    )
  }
}
