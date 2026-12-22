package com.lumiaiq.MotionCapture

import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.roundToInt

// Normalized upright coordinates in the uncropped 9:16 field of view.
internal data class SubjectWindow(val x: Double, val y: Double, val fraction: Double) {
    companion object {
        fun bounded(x: Double, y: Double, fraction: Double): SubjectWindow {
            require(x.isFinite() && y.isFinite() && fraction in 0.25..0.95)
            val edge = fraction / 2
            return SubjectWindow(x.coerceIn(edge, 1-edge), y.coerceIn(edge, 1-edge), fraction)
        }
    }

    // Keep the sensor's native aspect ratio. Camera2 then center-crops it to 16:9.
    fun sensorBox(width: Int, height: Int, orientation: Int): List<Int> {
        require(orientation == 90 || orientation == 270)
        val w = (width * fraction).roundToInt() and -2
        val h = (height * fraction).roundToInt() and -2
        val sign = if (orientation == 90) 1 else -1
        val dx = sign * (y - 0.5) * minOf(width.toDouble(), height * 16.0 / 9)
        val dy = -sign * (x - 0.5) * minOf(height.toDouble(), width * 9.0 / 16)
        val left = ((width-w)/2.0 + dx).roundToInt().coerceIn(0,width-w) and -2
        val top = ((height-h)/2.0 + dy).roundToInt().coerceIn(0,height-h) and -2
        return listOf(left, top, left+w, top+h)
    }
}

internal data class Torso(val x: Double, val y: Double, val height: Double, val rgb: List<Double>)

internal class SubjectLock {
    var status = "请将目标躯干置于框中央"
        private set
    private var started: Long? = null
    private var reference: Torso? = null
    private var last: Torso? = null
    private var count = 0
    private var seen = 0L
    private var moved = 0L
    private var lost = false

    // Reject discontinuities and keep the original shirt signature until the user reselects.
    fun update(window: SubjectWindow, t: Torso?, now: Long): SubjectWindow {
        if (lost) return window
        val first = started ?: now
        started = first
        if (reference == null && now - first > 2500) {
            lost = true
            status = "未锁定目标，请重选"
            return window
        }
        val previous = last
        val anchor = reference ?: previous
        if (reference != null && now-seen > 1200) {
            lost = true
            status = "目标丢失 · 取景已冻结，请重选"
            return window
        }
        if (t == null || t.height < 0.07 ||
            (reference == null && (abs(t.x-.5) > .22 || abs(t.y-.5) > .30)) ||
            (previous != null && hypot(t.x-previous.x,t.y-previous.y) > .18) ||
            (anchor != null && (t.height / anchor.height !in .60..1.65 ||
                t.rgb.indices.sumOf { abs(t.rgb[it]-anchor.rgb[it]) } > 115))) {
            if (reference == null) {
                last = null
                count = 0
            } else status = "目标暂失 · 保持取景"
            return window
        }
        seen = now
        last = t
        if (++count < 3) return window
        if (reference == null) reference = t
        status = "跟随中"
        if (now-moved < 200) return window
        fun step(delta: Double) = if (abs(delta) < .09) 0.0 else
            (delta * .45).coerceIn(-.085,.085) * window.fraction
        val next = SubjectWindow.bounded(window.x+step(t.x-.5), window.y+step(t.y-.5), window.fraction)
        if (next != window) moved = now
        return next
    }
}

// Use encoded sample timestamps, not the lower-rate preview.
internal class WindowFrameGuard {
    private var belowSince: Long? = null
    fun reset() { belowSince = null }
    fun shouldRestore(durationUs: Long, fps: Double?, now: Long): Boolean {
        if (durationUs < 1_000_000 || fps == null || fps >= 114) {
            reset()
            return false
        }
        val start = belowSince ?: now
        belowSince = start
        return now - start >= 1000
    }
}
