package expo.modules.upilistener

/**
 * Works out when the user has finished with a UPI app, from its resume and pause
 * events. Short trips away (a settings page, an SMS, a second look at the app)
 * belong to the same visit. No Android types, so it runs in plain unit tests.
 */
class PayVisitTracker(
  private val minVisitMs: Long = 8_000,
  private val waitMs: Long = 60_000,
) {
  data class Visit(val pkg: String, val startedAt: Long, val leftAt: Long)

  private var pkg: String? = null
  private var startedAt = 0L
  private var leftAt = 0L

  fun onResumed(p: String, at: Long) {
    // After a long gap it is a new visit, even in the same app. Live polling takes the old
    // one first; this matters when replaying past events after a restart.
    if (p != pkg || (leftAt != 0L && at - leftAt >= waitMs)) {
      pkg = p
      startedAt = at
    }
    leftAt = 0
  }

  fun onPaused(p: String, at: Long) {
    if (p == pkg) leftAt = at
  }

  /** The finished visit, once, when the user has been away long enough for a bank alert to arrive. */
  fun takeFinished(now: Long): Visit? {
    val p = pkg ?: return null
    if (leftAt == 0L || now - leftAt < waitMs) return null
    pkg = null
    return Visit(p, startedAt, leftAt).takeIf { it.leftAt - it.startedAt >= minVisitMs }
  }
}
