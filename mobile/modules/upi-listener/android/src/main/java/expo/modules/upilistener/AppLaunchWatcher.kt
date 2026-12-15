package expo.modules.upilistener

import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings

/**
 * Notices a UPI app coming to the foreground and, if today's budget is past its
 * alert threshold, shows the cooling-off overlay.
 *
 * Uses UsageStatsManager (Usage Access) rather than an AccessibilityService:
 * Play restricts accessibility APIs to accessibility use cases, while Usage
 * Access is the documented route for digital-wellbeing features. Reads usage
 * events only while the screen is on: every 1.5 s when a nudge is armed, every
 * 5 s when only the "Just paid?" reminder needs them, and never otherwise.
 */
class AppLaunchWatcher(private val ctx: Context) {
  private val handler = Handler(Looper.getMainLooper())
  private val usm = ctx.getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
  private val power = ctx.getSystemService(Context.POWER_SERVICE) as PowerManager
  // Start in the past: "Clear all" and the system kill this process, often right after a
  // payment, and the visit has to be rebuilt from the usage history.
  private var lastQuery = System.currentTimeMillis() - MAX_LOOKBACK_MS
  private var lastShownPkg: String? = null
  private var lastShownAt = 0L
  private var running = false
  private val visits = PayVisitTracker()

  private val tick = object : Runnable {
    override fun run() {
      if (!running) return
      val fast = try {
        check()
      } catch (_: SecurityException) {
        false // Usage access was revoked; keep quiet until it is granted again.
      }
      handler.postDelayed(this, if (fast) POLL_MS else SLOW_POLL_MS)
    }
  }

  fun start() {
    if (running) return
    running = true
    handler.post(tick)
  }

  fun stop() {
    running = false
    handler.removeCallbacks(tick)
    NudgeOverlay.dismiss()
  }

  /** Returns true while a nudge is armed, which needs the faster polling. */
  private fun check(): Boolean {
    val now = System.currentTimeMillis()
    val nudge = Store.nudge(ctx)
    val nudgeArmed = nudge.enabled && nudge.shouldNudge && Settings.canDrawOverlays(ctx)
    val remind = PaidReminder.isOn(ctx)
    // Screen off: leave lastQuery alone, so locking the phone after paying is still seen on wake.
    if (!power.isInteractive) return nudgeArmed
    val from = maxOf(lastQuery, now - MAX_LOOKBACK_MS)
    lastQuery = now
    if (!nudgeArmed && !remind) return false

    val events = usm.queryEvents(from - 500, now)
    val event = UsageEvents.Event()
    var foregrounded: String? = null
    while (events.hasNextEvent()) {
      events.getNextEvent(event)
      val resumed = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
        event.eventType == UsageEvents.Event.ACTIVITY_RESUMED
      } else {
        @Suppress("DEPRECATION")
        event.eventType == UsageEvents.Event.MOVE_TO_FOREGROUND
      }
      if (resumed && now - event.timeStamp < FRESH_MS) foregrounded = event.packageName
      if (event.packageName in Store.UPI_APPS) {
        if (resumed) visits.onResumed(event.packageName, event.timeStamp)
        else if (event.eventType == ACTIVITY_PAUSED) visits.onPaused(event.packageName, event.timeStamp)
      }
    }
    visits.takeFinished(now)?.let {
      if (it.leftAt > Store.lastVisitHandled(ctx)) {
        Store.setLastVisitHandled(ctx, it.leftAt)
        if (remind) PaidReminder.onVisitFinished(ctx, it)
      }
    }

    if (nudgeArmed) foregrounded?.let { maybeNudge(it, now, nudge) }
    return nudgeArmed
  }

  private fun maybeNudge(pkg: String, now: Long, nudge: Store.Nudge) {
    if (pkg !in Store.UPI_APPS) return
    // One pause per app visit: don't re-show while the user moves between screens.
    if (pkg == lastShownPkg && now - lastShownAt < REARM_MS) return
    lastShownPkg = pkg
    lastShownAt = now
    NudgeOverlay.show(ctx, nudge.message, nudge.pauseSeconds)
  }

  companion object {
    private const val POLL_MS = 1500L
    private const val SLOW_POLL_MS = 5_000L
    private const val FRESH_MS = 10_000L
    private const val MAX_LOOKBACK_MS = 30 * 60_000L
    // UsageEvents.Event.ACTIVITY_PAUSED, the same value as the older MOVE_TO_BACKGROUND.
    private const val ACTIVITY_PAUSED = 2
    private const val REARM_MS = 5 * 60_000L
  }
}
