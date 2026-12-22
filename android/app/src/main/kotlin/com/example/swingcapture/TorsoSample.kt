package com.lumiaiq.MotionCapture

import android.graphics.Bitmap
import android.graphics.Color
import com.google.mlkit.vision.pose.Pose
import com.google.mlkit.vision.pose.PoseLandmark
import kotlin.math.hypot

internal fun Pose.torso(bitmap: Bitmap): Torso? {
    val points = listOf(PoseLandmark.LEFT_SHOULDER, PoseLandmark.RIGHT_SHOULDER,
        PoseLandmark.LEFT_HIP, PoseLandmark.RIGHT_HIP).map {
        getPoseLandmark(it)?.takeIf { p -> p.inFrameLikelihood >= .70f }?.position ?: return null
    }
    val x = points.map { it.x }.average()
    val y = points.map { it.y }.average()
    val h = hypot((points[0].x+points[1].x)/2-x, (points[0].y+points[1].y)/2-y)*2
    if (!h.isFinite() || x !in 0.0..bitmap.width.toDouble() || y !in 0.0..bitmap.height.toDouble()) return null
    val colors = (-1..1).flatMap { row -> (-1..1).map { col ->
        bitmap.getPixel((x+col*h*.09).toInt().coerceIn(0,bitmap.width-1),
            (y+row*h*.12).toInt().coerceIn(0,bitmap.height-1))
    } }
    return Torso(x/bitmap.width, y/bitmap.height, h/bitmap.height,
        listOf(colors.map { Color.red(it) }.average(), colors.map { Color.green(it) }.average(),
            colors.map { Color.blue(it) }.average()))
}
