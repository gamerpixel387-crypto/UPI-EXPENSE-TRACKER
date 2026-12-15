package expo.modules.upilistener

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PayVisitTrackerTest {
  private val gpay = "gpay"

  @Test fun finishesOnceAfterTheWait() {
    val t = PayVisitTracker()
    t.onResumed(gpay, 1_000)
    t.onPaused(gpay, 31_000)
    assertNull(t.takeFinished(60_000))
    assertEquals(PayVisitTracker.Visit(gpay, 1_000, 31_000), t.takeFinished(91_000))
    assertNull(t.takeFinished(200_000))
  }

  @Test fun returningContinuesTheSameVisit() {
    val t = PayVisitTracker()
    t.onResumed(gpay, 1_000)
    t.onPaused(gpay, 2_000)
    t.onResumed(gpay, 20_000)
    assertNull(t.takeFinished(500_000)) // still open
    t.onPaused(gpay, 510_000)
    assertEquals(1_000L, t.takeFinished(570_000)?.startedAt)
  }

  @Test fun replayedHistoryKeepsSeparateVisitsApart() {
    val t = PayVisitTracker()
    t.onResumed(gpay, 1_000)
    t.onPaused(gpay, 30_000)
    t.onResumed(gpay, 600_000)
    t.onPaused(gpay, 620_000)
    assertEquals(PayVisitTracker.Visit(gpay, 600_000, 620_000), t.takeFinished(700_000))
  }

  @Test fun ignoresAnAccidentalOpen() {
    val t = PayVisitTracker()
    t.onResumed(gpay, 1_000)
    t.onPaused(gpay, 3_000)
    assertNull(t.takeFinished(100_000))
  }

  @Test fun ignoresPausesOfOtherApps() {
    val t = PayVisitTracker()
    t.onPaused("phonepe", 500)
    t.onResumed(gpay, 1_000)
    t.onPaused("phonepe", 40_000)
    assertNull(t.takeFinished(500_000))
  }
}
