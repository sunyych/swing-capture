package com.lumiaiq.MotionCapture

import android.app.Activity
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.view.TextureView
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.pose.PoseDetection
import com.google.mlkit.vision.pose.defaults.PoseDetectorOptions
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.File

/** Debug only. Launch from adb with a private pose.jpg fixture or --ez live true. */
class PoseBenchmarkActivity : Activity() {
    private val live by lazy { intent.getBooleanExtra("live", false) }
    private lateinit var view: TextureView
    private var engine: AndroidHighSpeedCaptureEngine? = null
    private val tag = "SwingBench"
    private val sampler = PreviewPoseSampler()
    private var request: ((Long) -> Unit)? = null
    private var frames = 0
    private var lastStamp = -1L
    private var stopped = false
    // Synthetic moving subject for reproducible tracking load. Only the ML input
    // is modified. The recording is always the unmodified camera stream.
    private fun overlaySubject(bitmap: Bitmap, stamp: Long) {
        val top = bitmap.height / 2 - 80 + (70 * kotlin.math.sin(stamp / 350.0)).toInt()
        android.graphics.Canvas(bitmap).drawBitmap(fixture, null,
            android.graphics.Rect(12, top, 276, top + 176), null)
    }

    private val fixture by lazy {
        val src = BitmapFactory.decodeFile(File(filesDir, "pose.jpg").path)
        Bitmap.createScaledBitmap(src, 384, 256, true)
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        view = TextureView(this)
        setContentView(view)
        if (!live) {
            runMode(0)
        } else if (checkSelfPermission(android.Manifest.permission.CAMERA) != 0) {
            requestPermissions(arrayOf(android.Manifest.permission.CAMERA), 1)
        } else startLive()
    }

    override fun onRequestPermissionsResult(code: Int, names: Array<out String>, grants: IntArray) {
        super.onRequestPermissionsResult(code, names, grants)
        if (grants.firstOrNull() == 0) startLive() else finish()
    }

    private fun startLive() {
        if (stopped) return
        if (!view.isAvailable) {
            view.postDelayed({ startLive() }, 80)
            return
        }
        view.surfaceTextureListener = object : TextureView.SurfaceTextureListener {
            override fun onSurfaceTextureAvailable(s: android.graphics.SurfaceTexture, w: Int, h: Int) = Unit
            override fun onSurfaceTextureSizeChanged(s: android.graphics.SurfaceTexture, w: Int, h: Int) = Unit
            override fun onSurfaceTextureDestroyed(s: android.graphics.SurfaceTexture) = true
            override fun onSurfaceTextureUpdated(s: android.graphics.SurfaceTexture) {
                val pts = s.timestamp
                if (pts <= lastStamp) return
                lastStamp = pts
                frames++
                sampler.offer {
                    val work = request
                    request = null
                    if (work != null) work(pts / 1000000) else sampler.complete()
                }
            }
        }
        engine = AndroidHighSpeedCaptureEngine(this).also { it.attachPreviewView(view) }
        view.postDelayed({
            call("startBuffering", mapOf("preRollMs" to 4000)) {
                view.postDelayed({ runMode(if (intent.getBooleanExtra("compare", false)) 0 else 2) }, 1200)
            }
        }, 900)
    }

    private fun call(name: String, args: Map<String, Any>, done: () -> Unit) {
        engine?.handleMethodCall(MethodCall(name, args), object : MethodChannel.Result {
            override fun success(result: Any?) {
                Log.i(tag, "$name $result")
                if (!stopped) done()
            }
            override fun error(code: String, message: String?, details: Any?) {
                Log.e(tag, "$code $message")
                finish()
            }
            override fun notImplemented() = finish()
        })
    }

    private fun save(label: String, done: () -> Unit) {
        val now = System.currentTimeMillis()
        val file = File(filesDir, "high_speed_clips/Bench_${label}_$now.mp4")
        file.parentFile?.mkdirs()
        call("saveBufferedClip", mapOf("triggerEpochMs" to now, "outputPath" to file.path), done)
    }

    private fun runMode(index: Int) {
        if (stopped) return
        val label = listOf("cpu", "gpuPreferred", "default").getOrNull(index)
        if (label == null) {
            Log.i(tag, "DONE")
            finish()
            return
        }
        val options = PoseDetectorOptions.Builder().setDetectorMode(PoseDetectorOptions.STREAM_MODE)
        if (index == 0) options.setPreferredHardwareConfigs(PoseDetectorOptions.CPU)
        if (index == 1) options.setPreferredHardwareConfigs(PoseDetectorOptions.CPU_GPU, PoseDetectorOptions.CPU)
        val detector = PoseDetection.getClient(options.build())
        val times = mutableListOf<Double>()
        var hits = 0
        var warm = 20
        var start = 0L
        var firstFrame = 0
        var prev = -1L
        val gaps = mutableListOf<Long>()
        fun step(stamp: Long = 0L) {
            if (stopped) {
                detector.close()
                return
            }
            val before = SystemClock.elapsedRealtimeNanos()
            if (warm == 0 && times.isEmpty()) { start = before; firstFrame = frames }
            val bitmap = if (live) view.poseBitmap() ?: run { sampler.complete(); request = { step(it) }; return } else fixture
            if (live && intent.getBooleanExtra("overlay", false)) overlaySubject(bitmap, stamp)
            detector.process(InputImage.fromBitmap(bitmap, 0)).addOnCompleteListener { task ->
                val now = SystemClock.elapsedRealtimeNanos()
                if (live) { bitmap.recycle(); sampler.complete() }
                if (!task.isSuccessful) {
                    Log.e(tag, label, task.exception)
                    detector.close()
                    runMode(index + 1)
                    return@addOnCompleteListener
                }
                if (warm > 0) warm-- else {
                    if (live) {
                        if (prev >= 0) gaps.add(stamp - prev)
                        prev = stamp
                    }
                    times.add((now - before) / 1e6)
                    if (task.result.allPoseLandmarks.isNotEmpty()) hits++
                }
                if (times.size >= 100 && now - start >= 5_000_000_000L) {
                    times.sort()
                    val n = times.size
                    Log.i(tag, "$label live=$live overlay=${intent.getBooleanExtra("overlay", false)} gapMs=${gaps.average()} preview=${(frames-firstFrame)*1e9/(now-start)} n=$n hits=$hits fps=${n * 1e9 / (now-start)} p50=${times[n/2]} p95=${times[n*95/100]} p99=${times[n*99/100]}")
                    detector.close()
                    if (live) save(label) { runMode(index + 1) } else runMode(index + 1)
                } else if (live) request = { step(it) } else view.post { step() }
            }
        }
        if (live) request = { step(it) } else step()
    }

    override fun onDestroy() {
        stopped = true
        sampler.clear()
        engine?.dispose()
        super.onDestroy()
    }
}
