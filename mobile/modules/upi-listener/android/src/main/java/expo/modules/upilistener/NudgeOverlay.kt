package expo.modules.upilistener

import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.CountDownTimer
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView

/**
 * The cooling-off card: remaining budget, a short countdown, then the user
 * chooses. It never blocks payment: "Continue" always becomes available, and
 * the user can go back instead. Built in code so the module needs no resources.
 */
object NudgeOverlay {
  private var view: View? = null
  private var timer: CountDownTimer? = null

  fun show(ctx: Context, message: String, pauseSeconds: Int) {
    dismiss()
    val wm = ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    val dp = ctx.resources.displayMetrics.density

    val card = LinearLayout(ctx).apply {
      orientation = LinearLayout.VERTICAL
      setPadding((20 * dp).toInt(), (20 * dp).toInt(), (20 * dp).toInt(), (16 * dp).toInt())
      background = GradientDrawable().apply {
        setColor(Color.parseColor("#1C1B1F"))
        cornerRadius = 20 * dp
      }
      elevation = 12 * dp
    }
    val heading = TextView(ctx).apply {
      text = "Take a breath"
      setTextColor(Color.parseColor("#FFB4A9"))
      textSize = 14f
    }
    val body = TextView(ctx).apply {
      text = message
      setTextColor(Color.WHITE)
      textSize = 20f
      setPadding(0, (6 * dp).toInt(), 0, (14 * dp).toInt())
    }
    val row = LinearLayout(ctx).apply {
      orientation = LinearLayout.HORIZONTAL
      gravity = Gravity.END
    }
    val back = Button(ctx).apply {
      text = "Not now"
      setOnClickListener {
        dismiss()
        ctx.startActivity(Intent(Intent.ACTION_MAIN).apply {
          addCategory(Intent.CATEGORY_HOME)
          flags = Intent.FLAG_ACTIVITY_NEW_TASK
        })
      }
    }
    val proceed = Button(ctx).apply {
      isEnabled = false
      text = "Continue in $pauseSeconds"
      setOnClickListener { dismiss() }
    }
    row.addView(back)
    row.addView(proceed)
    card.addView(heading)
    card.addView(body)
    card.addView(row)

    val params = WindowManager.LayoutParams(
      WindowManager.LayoutParams.MATCH_PARENT,
      WindowManager.LayoutParams.WRAP_CONTENT,
      WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
      WindowManager.LayoutParams.FLAG_DIM_BEHIND,
      PixelFormat.TRANSLUCENT,
    ).apply {
      gravity = Gravity.CENTER
      dimAmount = 0.6f
      horizontalMargin = 0.04f
    }
    wm.addView(card, params)
    view = card

    timer = object : CountDownTimer(pauseSeconds * 1000L, 1000L) {
      override fun onTick(msLeft: Long) {
        proceed.text = "Continue in ${(msLeft + 999) / 1000}"
      }

      override fun onFinish() {
        proceed.text = "Continue"
        proceed.isEnabled = true
      }
    }.start()
  }

  fun dismiss() {
    timer?.cancel()
    timer = null
    val v = view ?: return
    view = null
    try {
      (v.context.getSystemService(Context.WINDOW_SERVICE) as WindowManager).removeView(v)
    } catch (_: IllegalArgumentException) {
      // already removed
    }
  }
}
