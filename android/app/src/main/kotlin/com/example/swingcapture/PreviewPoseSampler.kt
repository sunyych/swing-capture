package com.lumiaiq.MotionCapture

import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.TextureView

/** Main-thread latest-frame mailbox. Never queue bitmaps or wait on the encoder. */
internal class PreviewPoseSampler {
    private val handler = Handler(Looper.getMainLooper())
    private var pending: (() -> Unit)? = null
    private var busy = false
    private var nextStart = 0L
    private val dispatch = Runnable {
        val work = pending ?: return@Runnable
        pending = null
        busy = true
        nextStart = SystemClock.uptimeMillis() + 20L
        work()
    }

    fun offer(work: () -> Unit) {
        val scheduled = pending != null
        pending = work
        if (!busy && !scheduled) handler.postAtTime(dispatch, nextStart)
    }

    fun complete() {
        busy = false
        if (pending != null) handler.postAtTime(dispatch, nextStart)
    }

    fun clear() {
        pending = null
        handler.removeCallbacks(dispatch)
    }
}

internal fun TextureView.poseBitmap() = runCatching {
    val w = minOf(width, 288)
    getBitmap(w, maxOf(1, height * w / width))
}.getOrNull()

// SurfaceTexture timestamps need not share the wall-clock epoch used by Dart.
internal class PreviewFrameClock {
    private var previousNs: Long? = null
    private var offsetMs = 0L

    fun reset() {
        previousNs = null
    }

    fun accept(ptsNs: Long, nowMs: Long): Long? {
        val last = previousNs
        if (ptsNs == last) return null
        val ptsMs = ptsNs / 1_000_000L
        if (last == null || ptsNs < last || kotlin.math.abs(nowMs - (ptsMs + offsetMs)) > 500) {
            offsetMs = nowMs - ptsMs
        }
        previousNs = ptsNs
        return ptsMs + offsetMs
    }
}
