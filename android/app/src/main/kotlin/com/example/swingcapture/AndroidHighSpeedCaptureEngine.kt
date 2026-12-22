package com.lumiaiq.MotionCapture

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Rect
import android.graphics.SurfaceTexture
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraConstrainedHighSpeedCaptureSession
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureFailure
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.TotalCaptureResult
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMuxer
import android.media.MediaRecorder
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.util.Range
import android.util.Size
import android.view.Surface
import android.view.TextureView
import androidx.core.content.ContextCompat
import android.app.Activity
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.File
import java.nio.ByteBuffer
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import kotlin.math.abs
import kotlin.math.roundToInt

private const val HIGH_SPEED_TAG = "SwingHighSpeed"
private const val DEFAULT_ROLLING_SECONDS = 4
private const val DEFAULT_SENSITIVITY = 0.55
private const val MOTION_SAMPLE_WIDTH = 160
private const val MOTION_SAMPLE_HEIGHT = 90
private const val MOTION_SAMPLE_INTERVAL_MS = 33L
private const val MOTION_TRIGGER_DEBOUNCE_MS = 1800L
private const val BUFFER_STATE_INTERVAL_MS = 500L
private const val SYNC_FRAME_INTERVAL_MS = 1000L
private const val PREVIEW_WIDTH = 1920
private const val PREVIEW_HEIGHT = 1080

internal data class CaptureProfile(
    val width: Int,
    val height: Int,
    val fps: Int,
)

internal fun captureProfilePriority(): List<CaptureProfile> {
    return listOf(
        CaptureProfile(width = 1280, height = 720, fps = 120),
        CaptureProfile(width = 1920, height = 1080, fps = 120),
        CaptureProfile(width = 1920, height = 1080, fps = 60),
        CaptureProfile(width = 1280, height = 720, fps = 60),
        CaptureProfile(width = 1920, height = 1080, fps = 30),
    )
}

internal enum class PreviewRebindAction {
    NONE,
    RESTART_PREVIEW,
    RESTART_CAPTURE,
}

internal fun previewRebindAction(
    viewChanged: Boolean,
    captureActive: Boolean,
    previewActive: Boolean,
): PreviewRebindAction {
    if (!viewChanged) {
        return PreviewRebindAction.NONE
    }
    return when {
        captureActive -> PreviewRebindAction.RESTART_CAPTURE
        previewActive -> PreviewRebindAction.RESTART_PREVIEW
        else -> PreviewRebindAction.NONE
    }
}

internal fun shouldReusePreviewSurface(
    existingSurfaceValid: Boolean,
    existingOwner: Any?,
    currentTexture: Any?,
): Boolean {
    return existingSurfaceValid && existingOwner === currentTexture
}

internal fun canSamplePreviewBitmap(
    viewAvailable: Boolean,
    currentTexture: Any?,
    lastRenderedTexture: Any?,
): Boolean {
    return viewAvailable && currentTexture != null && currentTexture === lastRenderedTexture
}

private object IgnoredMethodResult : MethodChannel.Result {
    override fun success(result: Any?) = Unit

    override fun error(errorCode: String, errorMessage: String?, errorDetails: Any?) = Unit

    override fun notImplemented() = Unit
}

private data class NativeHighSpeedConfig(
    val cameraId: String,
    val facing: Int?,
    val size: Size,
    val fpsRange: Range<Int>,
    val targetFps: Int,
    val bitrateBps: Int,
    val orientationHintDegrees: Int,
    val constrainedHighSpeed: Boolean,
) {
    fun toMap(): Map<String, Any> {
        return mapOf(
            "cameraId" to cameraId,
            "lensDirection" to lensDirectionLabel(facing),
            "width" to size.width,
            "height" to size.height,
            "fps" to targetFps,
            "fpsRange" to mapOf(
                "lower" to fpsRange.lower,
                "upper" to fpsRange.upper,
            ),
            "bitrateBps" to bitrateBps,
            "orientationHintDegrees" to orientationHintDegrees,
            "codec" to MediaFormat.MIMETYPE_VIDEO_AVC,
            "highSpeed" to constrainedHighSpeed,
        )
    }
}

private data class NativePreviewConfig(
    val cameraId: String,
    val facing: Int?,
    val size: Size,
)

private data class SavedClipResult(
    val file: File,
    val durationMs: Long,
    val frameCount: Int,
    val achievedFps: Double?,
)

internal data class RollingBufferMetrics(
    val sampleCount: Int,
    val durationUs: Long,
    val sizeBytes: Long,
    val keyFrameCount: Int,
    val achievedFps: Double?,
) {
    companion object {
        fun empty(): RollingBufferMetrics {
            return RollingBufferMetrics(
                sampleCount = 0,
                durationUs = 0L,
                sizeBytes = 0L,
                keyFrameCount = 0,
                achievedFps = null,
            )
        }
    }
}

class AndroidHighSpeedCaptureEngine(
    private val activity: Activity,
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val encoderExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private val clipSaverExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private val codecLock = Any()
    private val rollingBuffer = RustEncodedRollingBuffer()
    private val motionDetector = NativeMotionDetector(
        sampleWidth = MOTION_SAMPLE_WIDTH,
        sampleHeight = MOTION_SAMPLE_HEIGHT,
        sensitivity = DEFAULT_SENSITIVITY,
    )

    private val clipDirectory: File by lazy {
        File(activity.filesDir, "high_speed_clips").apply { mkdirs() }
    }

    private var eventSink: EventChannel.EventSink? = null
    private var previewView: TextureView? = null
    private var previewSurface: Surface? = null
    private var previewSurfaceTexture: SurfaceTexture? = null
    private var lastRenderedPreviewTexture: SurfaceTexture? = null
    private var encoderInputSurface: Surface? = null
    private var encoder: MediaCodec? = null
    private var captureSession: CameraConstrainedHighSpeedCaptureSession? = null
    private var standardSession: CameraCaptureSession? = null
    private var cameraDevice: CameraDevice? = null
    private var pendingStartResult: MethodChannel.Result? = null
    private var pendingCandidates: ArrayDeque<NativeHighSpeedConfig> = ArrayDeque()
    private var activeConfig: NativeHighSpeedConfig? = null
    private var rollingSeconds: Int = DEFAULT_ROLLING_SECONDS
    private var debugLogging: Boolean = false
    private var drainLoopActive: Boolean = false
    private var encoderGeneration: Long = 0L
    private var cameraGeneration: Long = 0L
    private var sessionGeneration: Long = 0L
    private var captureStarting: Boolean = false
    private var captureRunning: Boolean = false
    private var previewRequested: Boolean = false
    private var previewStarting: Boolean = false
    private var previewRunning: Boolean = false
    private var externalOwnerSuspended: Boolean = false
    private var selectedLensFacing: Int = CameraCharacteristics.LENS_FACING_BACK
    private var requestedZoomRatio: Float = 1f
    private var activePreviewConfig: NativePreviewConfig? = null
    private var lastCaptureArgs: Map<Any?, Any?> = emptyMap()
    private var pendingPreviewCaptureRestartArgs: Map<Any?, Any?>? = null
    private var pendingPreviewCaptureRestartResult: MethodChannel.Result? = null
    private var clipSaveInFlight: Boolean = false
    private var lastMotionTriggerMs: Long = 0L

    var roomMode = false
    private val motionSamplingRunnable = object : Runnable {
        override fun run() {
            sampleMotionFrame()
            if (captureRunning) {
                mainHandler.postDelayed(this, MOTION_SAMPLE_INTERVAL_MS)
            }
        }
    }
    private val bufferStateRunnable = object : Runnable {
        override fun run() {
            emitBufferState()
            if (captureRunning) {
                mainHandler.postDelayed(this, BUFFER_STATE_INTERVAL_MS)
            }
        }
    }
    private val syncFrameRunnable = object : Runnable {
        override fun run() {
            val codec = synchronized(codecLock) { encoder }
            if (captureRunning && codec != null) {
                try {
                    codec.setParameters(
                        Bundle().apply {
                            putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0)
                        },
                    )
                } catch (_: Exception) {
                }
                mainHandler.postDelayed(this, SYNC_FRAME_INTERVAL_MS)
            }
        }
    }

    val isRunningOrStarting: Boolean
        get() = captureRunning || captureStarting

    val isPreviewActive: Boolean
        get() = previewRunning || previewStarting || captureRunning || captureStarting

    val isPreviewFrameAvailable: Boolean
        get() {
            val view = previewView ?: return false
            return canSamplePreviewBitmap(
                viewAvailable = view.isAvailable,
                currentTexture = view.surfaceTexture,
                lastRenderedTexture = lastRenderedPreviewTexture,
            )
        }

    fun attachEventSink(sink: EventChannel.EventSink?) {
        eventSink = sink
    }

    fun attachPreviewView(view: TextureView) {
        val previousView = previewView
        val rebindAction = previewRebindAction(
            viewChanged = previousView != null && previousView !== view,
            captureActive = captureRunning || captureStarting,
            previewActive = previewRunning || previewStarting,
        )
        previewView = view
        previewRequested = true
        lastRenderedPreviewTexture = null
        when (rebindAction) {
            PreviewRebindAction.RESTART_CAPTURE -> {
                log("Camera", "Preview view changed; restarting capture on its new Surface.")
                queueCaptureRestartForPreviewSurface()
            }
            PreviewRebindAction.RESTART_PREVIEW -> {
                previewStarting = false
                previewRunning = false
                releaseCameraSession()
            }
            PreviewRebindAction.NONE -> Unit
        }
        if (view.isAvailable) {
            view.surfaceTexture?.let(::onPreviewSurfaceAvailable)
        }
    }

    fun detachPreviewView(view: TextureView) {
        if (previewView === view) {
            previewView = null
            lastRenderedPreviewTexture = null
            stopCaptureInternal(sendStoppedEvent = false, resumePreview = false)
        }
    }

    fun onPreviewSurfaceAvailable(surface: SurfaceTexture) {
        val view = previewView
        if (view == null || !view.isAvailable || view.surfaceTexture !== surface) {
            return
        }
        lastRenderedPreviewTexture = null
        val restartArgs = pendingPreviewCaptureRestartArgs
        if (restartArgs != null) {
            val restartResult = pendingPreviewCaptureRestartResult
            pendingPreviewCaptureRestartArgs = null
            pendingPreviewCaptureRestartResult = null
            startCapture(restartArgs, restartResult ?: IgnoredMethodResult)
            return
        }
        ensurePreviewSession()
    }

    fun onPreviewSurfaceDestroyed(surface: SurfaceTexture) {
        if (lastRenderedPreviewTexture === surface) {
            lastRenderedPreviewTexture = null
        }
        if (previewSurfaceTexture !== surface) {
            return
        }
        when (
            previewRebindAction(
                viewChanged = true,
                captureActive = captureRunning || captureStarting,
                previewActive = previewRunning || previewStarting,
            )
        ) {
            PreviewRebindAction.RESTART_CAPTURE -> queueCaptureRestartForPreviewSurface()
            PreviewRebindAction.RESTART_PREVIEW,
            PreviewRebindAction.NONE,
            -> {
                previewStarting = false
                previewRunning = false
                releaseCameraSession()
            }
        }
    }

    fun onPreviewFrameAvailable(surface: SurfaceTexture) {
        val view = previewView ?: return
        if (view.isAvailable && view.surfaceTexture === surface) {
            lastRenderedPreviewTexture = surface
        }
    }

    private fun queueCaptureRestartForPreviewSurface() {
        val restartArgs = lastCaptureArgs.toMap()
        val restartResult = pendingStartResult
        pendingStartResult = null
        stopCaptureInternal(sendStoppedEvent = false, resumePreview = false)
        pendingPreviewCaptureRestartArgs = restartArgs
        pendingPreviewCaptureRestartResult = restartResult
    }

    private fun cancelPendingPreviewCaptureRestart() {
        val restartResult = pendingPreviewCaptureRestartResult
        pendingPreviewCaptureRestartArgs = null
        pendingPreviewCaptureRestartResult = null
        restartResult?.error(
            "capture_stopped",
            "Capture was stopped before the replacement preview Surface became available.",
            null,
        )
    }

    fun dispose() {
        previewRequested = false
        stopCaptureInternal(sendStoppedEvent = false)
        rollingBuffer.close()
        eventSink = null
        previewView = null
        encoderExecutor.shutdown()
        clipSaverExecutor.shutdown()
    }

    fun handleMethodCall(call: MethodCall, result: MethodChannel.Result): Boolean {
        when (call.method) {
            "startPreview" -> {
                previewRequested = true
                externalOwnerSuspended = false
                ensurePreviewSession()
                result.success(null)
                return true
            }
            "stopPreview" -> {
                stopPreviewAndRelease()
                result.success(null)
                return true
            }
            "getCapabilities" -> {
                result.success(getCapabilities())
                return true
            }
            "startCapture" -> {
                val args = call.arguments as? Map<*, *> ?: emptyMap<Any, Any>()
                startCapture(args, result)
                return true
            }
            "startBuffering" -> {
                val args = call.arguments as? Map<*, *> ?: emptyMap<Any, Any>()
                val rollingMs =
                    ((args["preRollMs"] as? Number)?.toLong() ?: DEFAULT_ROLLING_SECONDS * 1000L) +
                        ((args["postRollMs"] as? Number)?.toLong() ?: 0L)
                startCapture(
                    args + mapOf(
                        "rollingSeconds" to (rollingMs / 1000L).coerceAtLeast(1L).toInt(),
                    ),
                    result,
                )
                return true
            }
            "stopCapture" -> {
                stopCaptureInternal(sendStoppedEvent = true)
                result.success(null)
                return true
            }
            "stopBuffering" -> {
                stopCaptureInternal(sendStoppedEvent = true)
                result.success(null)
                return true
            }
            "saveRoomClip", "saveBufferedClip" -> {
                val args = call.arguments as? Map<*, *> ?: emptyMap<Any, Any>()
                val outputPath = args["outputPath"] as? String
                val triggerEpochMs = (args["triggerEpochMs"] as? Number)?.toLong()
                if (outputPath.isNullOrBlank() || triggerEpochMs == null) {
                    result.error(
                        "invalid_args",
                        "saveBufferedClip requires outputPath/triggerEpochMs",
                        null
                    )
                    return true
                }
                saveRollingClip(
                    triggerEpochMs = triggerEpochMs,
                    motionScore = 0.0,
                    outputFile = File(outputPath),
                    result = result,
                    withTiming = call.method == "saveRoomClip",
                )
                return true
            }
            "setSensitivity" -> {
                val value = (call.arguments as? Number)?.toDouble()
                    ?: ((call.arguments as? Map<*, *>)?.get("sensitivity") as? Number)
                        ?.toDouble()
                    ?: DEFAULT_SENSITIVITY
                motionDetector.setSensitivity(value)
                result.success(null)
                return true
            }
            "getSavedClips" -> {
                result.success(savedClipMaps())
                return true
            }
            "switchCamera" -> {
                switchCamera(result)
                return true
            }
            "selectWindow" -> {
                try {
                    selectWindow(call)
                    result.success(null)
                } catch (error: Exception) {
                    result.error("framing", error.message, null)
                }
                return true
            }
            "setZoomRatio" -> {
                clearFraming()
                val ratio = (call.arguments as? Number)?.toFloat() ?: 1f
                setZoomRatio(ratio)
                result.success(null)
                return true
            }
            else -> return false
        }
    }

    fun stopCaptureForLegacyRebind() {
        externalOwnerSuspended = true
        stopCaptureInternal(sendStoppedEvent = false, resumePreview = false)
    }

    fun stopPreviewAndRelease() {
        previewRequested = false
        externalOwnerSuspended = false
        stopCaptureInternal(sendStoppedEvent = false, resumePreview = false)
    }

    fun resumeAfterExternalOwner() {
        externalOwnerSuspended = false
        ensurePreviewSession()
    }

    @SuppressLint("MissingPermission")
    private fun ensurePreviewSession() {
        if (
            !previewRequested ||
            externalOwnerSuspended ||
            captureRunning ||
            captureStarting ||
            previewStarting
        ) {
            return
        }
        val view = previewView
        if (view == null || !view.isAvailable || view.surfaceTexture == null) {
            return
        }
        if (
            ContextCompat.checkSelfPermission(activity, Manifest.permission.CAMERA) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            sendError("camera_permission_missing", "Camera permission is required.")
            return
        }
        val config = selectPreviewConfig()
        if (config == null) {
            sendError("camera_unavailable", "No Camera2 preview camera is available.")
            return
        }
        if (
            previewRunning &&
            cameraDevice?.id == config.cameraId &&
            activePreviewConfig == config
        ) {
            sendCameraState(config.cameraId, config.facing)
            return
        }

        previewStarting = true
        previewRunning = false
        activePreviewConfig = config
        val existingDevice = cameraDevice
        if (existingDevice != null && existingDevice.id == config.cameraId) {
            releaseCaptureSessions()
            configurePreviewSession(existingDevice, config)
            return
        }

        releaseCameraSession()
        val generation = cameraGeneration
        val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        try {
            manager.openCamera(
                config.cameraId,
                object : CameraDevice.StateCallback() {
                    override fun onOpened(device: CameraDevice) {
                        if (
                            generation != cameraGeneration ||
                            !previewRequested ||
                            externalOwnerSuspended ||
                            captureStarting
                        ) {
                            device.close()
                            return
                        }
                        cameraDevice = device
                        configurePreviewSession(device, config)
                    }

                    override fun onDisconnected(device: CameraDevice) {
                        handleCameraDeviceFailure(
                            device = device,
                            generation = generation,
                            code = "camera_disconnected",
                            message = "Camera2 device disconnected.",
                        )
                    }

                    override fun onError(device: CameraDevice, error: Int) {
                        handleCameraDeviceFailure(
                            device = device,
                            generation = generation,
                            code = "camera_open_failed",
                            message = "Camera2 device error: $error.",
                        )
                    }
                },
                mainHandler,
            )
        } catch (error: Exception) {
            previewStarting = false
            previewRunning = false
            sendError(
                "camera_open_failed",
                error.message ?: "Unable to open Camera2 preview.",
            )
        }
    }

    private fun configurePreviewSession(
        device: CameraDevice,
        config: NativePreviewConfig,
    ) {
        val surface = previewSurfaceFor(config.size)
        if (surface == null) {
            previewStarting = false
            sendError("no_preview", "Native preview Surface is unavailable.")
            return
        }
        val generation = sessionGeneration
        try {
            device.createCaptureSession(
                listOf(surface),
                object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(session: CameraCaptureSession) {
                        if (
                            generation != sessionGeneration ||
                            cameraDevice !== device ||
                            !previewRequested ||
                            externalOwnerSuspended ||
                            captureStarting
                        ) {
                            session.close()
                            return
                        }
                        standardSession = session
                        startPreviewRepeating(device, session, config, surface)
                    }

                    override fun onConfigureFailed(session: CameraCaptureSession) {
                        session.close()
                        if (generation != sessionGeneration) {
                            return
                        }
                        previewStarting = false
                        previewRunning = false
                        sendError(
                            "preview_session_failed",
                            "Unable to configure Camera2 preview session.",
                        )
                    }
                },
                mainHandler,
            )
        } catch (error: Exception) {
            previewStarting = false
            previewRunning = false
            sendError(
                "preview_session_failed",
                error.message ?: "Unable to create Camera2 preview session.",
            )
        }
    }

    private fun startPreviewRepeating(
        device: CameraDevice,
        session: CameraCaptureSession,
        config: NativePreviewConfig,
        surface: Surface,
    ) {
        val generation = sessionGeneration
        try {
            val builder = device.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW)
            builder.addTarget(surface)
            builder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
            builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON)
            builder.set(
                CaptureRequest.CONTROL_AF_MODE,
                CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO,
            )
            applyZoom(builder, config.cameraId)
            session.setRepeatingRequest(
                builder.build(),
                object : CameraCaptureSession.CaptureCallback() {
                    override fun onCaptureCompleted(
                        session: CameraCaptureSession,
                        request: CaptureRequest,
                        result: TotalCaptureResult,
                    ) {
                        if (
                            generation != sessionGeneration ||
                            standardSession !== session ||
                            cameraDevice !== device ||
                            !previewRequested ||
                            externalOwnerSuspended
                        ) {
                            return
                        }
                        if (!previewRunning && !captureStarting) {
                            previewStarting = false
                            previewRunning = true
                            emit(
                                "CameraReady",
                                mapOf(
                                    "cameraId" to config.cameraId,
                                    "lensDirection" to lensDirectionLabel(config.facing),
                                    "width" to config.size.width,
                                    "height" to config.size.height,
                                    "highSpeed" to false,
                                ),
                            )
                            sendCameraState(config.cameraId, config.facing)
                            log(
                                "Camera",
                                "Preview started ${config.size.width}x${config.size.height} " +
                                    "camera=${config.cameraId}",
                            )
                        }
                    }

                    override fun onCaptureFailed(
                        session: CameraCaptureSession,
                        request: CaptureRequest,
                        failure: CaptureFailure,
                    ) {
                        if (
                            generation != sessionGeneration ||
                            standardSession !== session ||
                            cameraDevice !== device
                        ) {
                            return
                        }
                        previewStarting = false
                        previewRunning = false
                        sendError(
                            "preview_capture_failed",
                            "Camera2 preview capture failed: reason=${failure.reason}.",
                        )
                    }
                },
                mainHandler,
            )
        } catch (error: Exception) {
            previewStarting = false
            previewRunning = false
            sendError(
                "preview_capture_failed",
                error.message ?: "Unable to start Camera2 preview request.",
            )
        }
    }

    private fun previewSurfaceFor(size: Size): Surface? {
        val texture = previewView?.surfaceTexture ?: return null
        texture.setDefaultBufferSize(size.width, size.height)
        val existing = previewSurface
        if (
            existing != null &&
            shouldReusePreviewSurface(
                existingSurfaceValid = existing.isValid,
                existingOwner = previewSurfaceTexture,
                currentTexture = texture,
            )
        ) {
            return existing
        }
        try {
            existing?.release()
        } catch (_: Exception) {
        }
        return Surface(texture).also {
            previewSurface = it
            previewSurfaceTexture = texture
        }
    }

    private fun selectPreviewConfig(): NativePreviewConfig? {
        val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val cameraIds = manager.cameraIdList.sorted()
        for (cameraId in cameraIds) {
            val characteristics = try {
                manager.getCameraCharacteristics(cameraId)
            } catch (_: Exception) {
                continue
            }
            val facing = characteristics.get(CameraCharacteristics.LENS_FACING)
            if (facing != selectedLensFacing) {
                continue
            }
            val sizes = characteristics
                .get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
                ?.getOutputSizes(SurfaceTexture::class.java)
                ?.toList()
                .orEmpty()
            val size = sizes.firstOrNull {
                it.width == PREVIEW_WIDTH && it.height == PREVIEW_HEIGHT
            } ?: sizes.firstOrNull {
                it.width == 1280 && it.height == 720
            } ?: sizes
                .filter { it.width * 9 == it.height * 16 }
                .maxByOrNull { it.width * it.height }
                ?: sizes.maxByOrNull { it.width * it.height }
                ?: continue
            return NativePreviewConfig(cameraId = cameraId, facing = facing, size = size)
        }
        return null
    }

    private fun switchCamera(result: MethodChannel.Result) {
        val restartCapture = captureRunning || captureStarting
        val restartArgs = lastCaptureArgs
        selectedLensFacing = if (selectedLensFacing == CameraCharacteristics.LENS_FACING_BACK) {
            CameraCharacteristics.LENS_FACING_FRONT
        } else {
            CameraCharacteristics.LENS_FACING_BACK
        }
        requestedZoomRatio = 1f
        stopCaptureInternal(sendStoppedEvent = false, resumePreview = false)
        result.success(mapOf("lensDirection" to lensDirectionLabel(selectedLensFacing)))
        if (restartCapture && restartArgs.isNotEmpty()) {
            startCapture(
                restartArgs,
                object : MethodChannel.Result {
                    override fun success(result: Any?) = Unit

                    override fun error(
                        errorCode: String,
                        errorMessage: String?,
                        errorDetails: Any?,
                    ) = Unit

                    override fun notImplemented() = Unit
                },
            )
        } else {
            ensurePreviewSession()
        }
    }

    private var motionResumeAt = 0L
    private val frameGuard = WindowFrameGuard()
    private var window: SubjectWindow? = null
    private var lock: SubjectLock? = null
    private var crop: Rect? = null
    private var activeBounds: Rect? = null
    private var revision = 0L
    private var confirmedAt = 0L
    private var framingMessage = ""
    val following get() = lock != null
    val framingRevision get() = revision

    private fun framingState(message: String) {
        if (message == framingMessage) return
        framingMessage = message
        emit("Framing", mapOf("message" to message, "active" to (window != null)))
    }

    private fun clearFraming(message: String = "") {
        revision++
        window = null
        lock = null
        crop = null
        activeBounds = null
        framingState(message)
    }

    private fun restoreWide(message: String) {
        clearFraming(message)
        motionDetector.reset()
        motionResumeAt = android.os.SystemClock.elapsedRealtime() + 220
        if (captureRunning) setZoomRatio(1f)
    }

    private fun selectWindow(call: MethodCall) {
        if (call.argument<Boolean>("reset") == true) {
            restoreWide("")
            return
        }
        val config = activeConfig
        require(captureRunning && config != null && config.targetFps == 120 &&
            config.size == Size(1280,720)) { "需要先启动 720p 120fps 缓冲" }
        require(config.facing == CameraCharacteristics.LENS_FACING_BACK &&
            displayRotationDegrees() == 0 && config.orientationHintDegrees in listOf(90,270)) {
            "请使用竖屏后摄"
        }
        require(window == null && abs(requestedZoomRatio-1f) < .001f) { "请先恢复全景" }
        val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val c = manager.getCameraCharacteristics(config.cameraId)
        require(c.get(CameraCharacteristics.SCALER_CROPPING_TYPE) ==
            CameraCharacteristics.SCALER_CROPPING_TYPE_FREEFORM) { "此镜头仅支持居中裁切，已保留全景" }
        val bounds = requireNotNull(c.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE))
        val selected = SubjectWindow.bounded(
            requireNotNull(call.argument<Double>("x")),
            requireNotNull(call.argument<Double>("y")),
            requireNotNull(call.argument<Double>("fraction")),
        )
        require(selected.fraction * (c.get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM) ?: 1f) >= 1) {
            "选区太小，请放大选框"
        }
        frameGuard.reset()
        activeBounds = bounds
        lock = if (call.argument<Boolean>("follow") == true) SubjectLock() else null
        moveWindow(selected)
    }

    private fun moveWindow(next: SubjectWindow) {
        val config = activeConfig ?: return
        val a = activeBounds ?: return
        val box = next.sensorBox(a.width(), a.height(), config.orientationHintDegrees)
        crop = Rect(a.left+box[0], a.top+box[1], a.left+box[2], a.top+box[3])
        val initial = window == null
        window = next
        if (initial) framingState("等待相机确认")
        motionDetector.reset()
        confirmedAt = 0
        val requestId = ++revision
        refreshRequests()
        mainHandler.postDelayed({
            if (revision == requestId && confirmedAt == 0L)
                restoreWide("未确认高速裁切，已请求恢复全景")
        }, 1200)
    }

    private fun confirmWindow(requestId: Long, result: TotalCaptureResult) {
        val expected = crop ?: return
        if (requestId != revision || confirmedAt != 0L) return
        val actual = result.get(android.hardware.camera2.CaptureResult.SCALER_CROP_REGION) ?: return
        if (abs(actual.left-expected.left) > 12 || abs(actual.top-expected.top) > 12 ||
            abs(actual.right-expected.right) > 12 || abs(actual.bottom-expected.bottom) > 12) return
        confirmedAt = android.os.SystemClock.elapsedRealtime()
        motionResumeAt = confirmedAt + 90
        framingState(lock?.status ?: "固定选区")
    }

    internal fun observeSubject(requestId: Long, torso: Torso?) {
        val tracker = lock ?: return
        val current = window ?: return
        val now = android.os.SystemClock.elapsedRealtime()
        if (revision != requestId || confirmedAt == 0L || now-confirmedAt < 90) return
        val next = tracker.update(current, torso, now)
        framingState(tracker.status)
        if (next != current) moveWindow(next)
    }

    private fun setZoomRatio(ratio: Float) {
        val cameraId = activeConfig?.cameraId ?: activePreviewConfig?.cameraId
        val facing = activeConfig?.facing ?: activePreviewConfig?.facing
        val zoomRange = cameraId?.let(::camera2ZoomRange) ?: Pair(1f, 1f)
        requestedZoomRatio = ratio.coerceIn(zoomRange.first, zoomRange.second)
        refreshRequests()
        if (cameraId != null) {
            sendCameraState(cameraId, facing)
        }
    }

    private fun refreshRequests() {
        val device = cameraDevice
        val preview = previewSurface
        val config = activeConfig
        when {
            device != null && preview != null && config != null && captureRunning -> {
                val encoderSurface = encoderInputSurface ?: return
                val highSpeed = captureSession
                if (highSpeed != null) {
                    startRepeatingBurst(
                        device,
                        highSpeed,
                        config,
                        preview,
                        encoderSurface,
                    )
                } else {
                    val session = standardSession ?: return
                    startRepeatingRequest(
                        device,
                        session,
                        config,
                        preview,
                        encoderSurface,
                    )
                }
            }
            device != null && preview != null && activePreviewConfig != null -> {
                val session = standardSession ?: return
                startPreviewRepeating(device, session, activePreviewConfig!!, preview)
            }
        }
    }

    private fun applyZoom(builder: CaptureRequest.Builder, cameraId: String) {
        val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val characteristics = try {
            manager.getCameraCharacteristics(cameraId)
        } catch (_: Exception) {
            return
        }
        crop?.let {
            builder.set(CaptureRequest.SCALER_CROP_REGION, it)
            return
        }
        val activeArray = characteristics.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE)
            ?: return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val zoomRatioRange = characteristics.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE)
            if (zoomRatioRange != null) {
                val zoom = requestedZoomRatio.coerceIn(
                    zoomRatioRange.lower,
                    zoomRatioRange.upper,
                )
                requestedZoomRatio = zoom
                builder.set(CaptureRequest.CONTROL_ZOOM_RATIO, zoom)
                return
            }
        }
        val maxZoom = characteristics
            .get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM)
            ?.coerceAtLeast(1f)
            ?: 1f
        val zoom = requestedZoomRatio.coerceIn(1f, maxZoom)
        requestedZoomRatio = zoom
        if (zoom <= 1.001f) {
            builder.set(CaptureRequest.SCALER_CROP_REGION, activeArray)
            return
        }
        val cropWidth = (activeArray.width() / zoom).roundToInt().coerceAtLeast(2)
        val cropHeight = (activeArray.height() / zoom).roundToInt().coerceAtLeast(2)
        val left = activeArray.left + (activeArray.width() - cropWidth) / 2
        val top = activeArray.top + (activeArray.height() - cropHeight) / 2
        builder.set(
            CaptureRequest.SCALER_CROP_REGION,
            Rect(left, top, left + cropWidth, top + cropHeight),
        )
    }

    private fun maxDigitalZoom(cameraId: String): Float {
        val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        return try {
            manager.getCameraCharacteristics(cameraId)
                .get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM)
                ?.coerceAtLeast(1f)
                ?: 1f
        } catch (_: Exception) {
            1f
        }
    }

    private fun camera2ZoomRange(cameraId: String): Pair<Float, Float> {
        val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        return try {
            val characteristics = manager.getCameraCharacteristics(cameraId)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                val range = characteristics.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE)
                if (range != null) {
                    return Pair(range.lower, range.upper.coerceAtLeast(range.lower))
                }
            }
            Pair(1f, maxDigitalZoom(cameraId))
        } catch (_: Exception) {
            Pair(1f, 1f)
        }
    }

    private fun sendCameraState(cameraId: String, facing: Int?) {
        val range = camera2ZoomRange(cameraId)
        requestedZoomRatio = requestedZoomRatio.coerceIn(range.first, range.second)
        emit(
            "camera_state",
            mapOf(
                "lensDirection" to lensDirectionLabel(facing),
                "minZoom" to range.first.toDouble(),
                "maxZoom" to range.second.toDouble(),
                "zoom" to requestedZoomRatio.toDouble(),
            ),
        )
    }

    @SuppressLint("MissingPermission")
    private fun startCapture(args: Map<*, *>, result: MethodChannel.Result) {
        val view = previewView
        if (view == null || !view.isAvailable || view.surfaceTexture == null) {
            result.error("no_preview", "Native preview Surface is not attached.", null)
            sendError("no_preview", "Native preview Surface is not attached.")
            return
        }
        if (
            ContextCompat.checkSelfPermission(activity, Manifest.permission.CAMERA) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            result.error("camera_permission_missing", "Camera permission is required.", null)
            sendError("camera_permission_missing", "Camera permission is required.")
            return
        }

        stopCaptureInternal(
            sendStoppedEvent = false,
            resumePreview = false,
            keepCameraDevice = true,
        )
        rollingSeconds =
            ((args["rollingSeconds"] as? Number)?.toInt() ?: DEFAULT_ROLLING_SECONDS)
                .coerceIn(1, 10)
        motionDetector.setSensitivity(
            ((args["sensitivity"] as? Number)?.toDouble() ?: DEFAULT_SENSITIVITY),
        )
        debugLogging = args["debug"] as? Boolean ?: false
        lastCaptureArgs = args.entries.associate { entry -> entry.key to entry.value }
        val candidates = selectCaptureCandidates(args)
        if (candidates.isEmpty()) {
            result.error(
                "high_speed_unavailable",
                "No Camera2 high-speed recording configuration is available.",
                null,
            )
            sendError(
                "high_speed_unavailable",
                "No Camera2 high-speed recording configuration is available.",
            )
            ensurePreviewSession()
            return
        }

        pendingStartResult = result
        pendingCandidates = ArrayDeque(candidates)
        captureStarting = true
        emitBufferState()
        tryStartNextCandidate()
    }

    @SuppressLint("MissingPermission")
    private fun tryStartNextCandidate(previousError: String? = null) {
        val config = pendingCandidates.removeFirstOrNull()
        if (config == null) {
            val message = previousError ?: "Camera2 high-speed session could not be created."
            val result = pendingStartResult
            pendingStartResult = null
            captureStarting = false
            result?.error("high_speed_start_failed", message, null)
            sendError("high_speed_start_failed", message)
            ensurePreviewSession()
            return
        }

        log(
            "Camera",
            "Trying ${config.size.width}x${config.size.height}@${config.targetFps} " +
                "mode=${if (config.constrainedHighSpeed) "hfr" else "standard"} " +
                "camera=${config.cameraId} fps=${config.fpsRange}",
        )
        activeConfig = config
        previewStarting = false
        previewRunning = false
        emitBufferState()
        rollingBuffer.reset(
            windowUs = rollingSeconds * 1_000_000L,
            targetFps = config.targetFps,
            width = config.size.width,
            height = config.size.height,
            orientationHintDegrees = config.orientationHintDegrees,
            bitrateBps = config.bitrateBps,
        )
        motionDetector.reset()
        try {
            val existingDevice = cameraDevice
            if (existingDevice == null || existingDevice.id != config.cameraId) {
                releaseCameraSession()
            } else {
                releaseCaptureSessions()
            }
            val generation = cameraGeneration
            startEncoder(config)
            if (existingDevice != null && existingDevice.id == config.cameraId) {
                configureCaptureSession(existingDevice, config)
                return
            }
            val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
            manager.openCamera(
                config.cameraId,
                object : CameraDevice.StateCallback() {
                    override fun onOpened(device: CameraDevice) {
                        if (
                            generation != cameraGeneration ||
                            !captureStarting ||
                            activeConfig != config
                        ) {
                            device.close()
                            return
                        }
                        cameraDevice = device
                        configureCaptureSession(device, config)
                    }

                    override fun onDisconnected(device: CameraDevice) {
                        handleCameraDeviceFailure(
                            device = device,
                            generation = generation,
                            code = "camera_disconnected",
                            message = "Camera2 device disconnected.",
                        )
                    }

                    override fun onError(device: CameraDevice, error: Int) {
                        handleCameraDeviceFailure(
                            device = device,
                            generation = generation,
                            code = "camera_open_failed",
                            message = "Camera2 device error: $error.",
                        )
                    }
                },
                mainHandler,
            )
        } catch (error: Exception) {
            failCandidate(error.message ?: "Unable to start high-speed camera.")
        }
    }

    private fun handleCameraDeviceFailure(
        device: CameraDevice,
        generation: Long,
        code: String,
        message: String,
    ) {
        device.close()
        if (generation != cameraGeneration) {
            return
        }
        if (cameraDevice === device) {
            cameraDevice = null
        }
        if (captureStarting || captureRunning) {
            failCandidate(message)
            return
        }
        previewStarting = false
        previewRunning = false
        sendError(code, message)
    }

    private fun startEncoder(config: NativeHighSpeedConfig) {
        val format = MediaFormat.createVideoFormat(
            MediaFormat.MIMETYPE_VIDEO_AVC,
            config.size.width,
            config.size.height,
        ).apply {
            setInteger(
                MediaFormat.KEY_COLOR_FORMAT,
                MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface,
            )
            setInteger(MediaFormat.KEY_BIT_RATE, config.bitrateBps)
            setInteger(MediaFormat.KEY_FRAME_RATE, config.targetFps)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
            // The Rust ring consumes samples in presentation order.
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                setInteger(MediaFormat.KEY_MAX_B_FRAMES, 0)
            }
        }
        val codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        val inputSurface = codec.createInputSurface()
        codec.start()
        val generation = synchronized(codecLock) {
            encoderGeneration += 1L
            encoder = codec
            encoderInputSurface = inputSurface
            drainLoopActive = true
            encoderGeneration
        }
        encoderExecutor.execute { drainEncoderLoop(generation) }
        log("Encoder", "Started AVC encoder ${config.size.width}x${config.size.height}@${config.targetFps}")
    }

    private fun configureCaptureSession(
        device: CameraDevice,
        config: NativeHighSpeedConfig,
    ) {
        val encoderSurface = encoderInputSurface
        val localPreviewSurface = previewSurfaceFor(config.size)
        if (localPreviewSurface == null || encoderSurface == null) {
            failCandidate("Preview or encoder Surface is unavailable.")
            return
        }
        val generation = sessionGeneration
        try {
            if (!config.constrainedHighSpeed) {
                configureStandardSession(
                    device = device,
                    config = config,
                    previewSurface = localPreviewSurface,
                    encoderSurface = encoderSurface,
                )
                return
            }
            device.createConstrainedHighSpeedCaptureSession(
                listOf(localPreviewSurface, encoderSurface),
                object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(session: CameraCaptureSession) {
                        if (
                            generation != sessionGeneration ||
                            !captureStarting ||
                            activeConfig != config ||
                            cameraDevice !== device
                        ) {
                            session.close()
                            return
                        }
                        val highSpeed = session as? CameraConstrainedHighSpeedCaptureSession
                        if (highSpeed == null) {
                            failCandidate("Camera did not create a constrained high-speed session.")
                            return
                        }
                        captureSession = highSpeed
                        startRepeatingBurst(
                            device = device,
                            session = highSpeed,
                            config = config,
                            previewSurface = localPreviewSurface,
                            encoderSurface = encoderSurface,
                        )
                    }

                    override fun onConfigureFailed(session: CameraCaptureSession) {
                        session.close()
                        if (generation != sessionGeneration) {
                            return
                        }
                        failCandidate("Unable to configure high-speed camera session.")
                    }
                },
                mainHandler,
            )
        } catch (error: Exception) {
            failCandidate(error.message ?: "Unable to create high-speed camera session.")
        }
    }

    private fun configureStandardSession(
        device: CameraDevice,
        config: NativeHighSpeedConfig,
        previewSurface: Surface,
        encoderSurface: Surface,
    ) {
        val generation = sessionGeneration
        try {
            device.createCaptureSession(
                listOf(previewSurface, encoderSurface),
                object : CameraCaptureSession.StateCallback() {
                    override fun onConfigured(session: CameraCaptureSession) {
                        if (
                            generation != sessionGeneration ||
                            !captureStarting ||
                            activeConfig != config ||
                            cameraDevice !== device
                        ) {
                            session.close()
                            return
                        }
                        standardSession = session
                        startRepeatingRequest(
                            device = device,
                            session = session,
                            config = config,
                            previewSurface = previewSurface,
                            encoderSurface = encoderSurface,
                        )
                    }

                    override fun onConfigureFailed(session: CameraCaptureSession) {
                        session.close()
                        if (generation != sessionGeneration) {
                            return
                        }
                        failCandidate("Unable to configure standard Camera2 recording session.")
                    }
                },
                mainHandler,
            )
        } catch (error: Exception) {
            failCandidate(error.message ?: "Unable to create standard Camera2 recording session.")
        }
    }

    private fun startRepeatingBurst(
        device: CameraDevice,
        session: CameraConstrainedHighSpeedCaptureSession,
        config: NativeHighSpeedConfig,
        previewSurface: Surface,
        encoderSurface: Surface,
    ) {
        val generation = sessionGeneration
        val requestId = revision
        try {
            val builder = device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD)
            builder.addTarget(previewSurface)
            builder.addTarget(encoderSurface)
            builder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
            builder.set(
                CaptureRequest.CONTROL_CAPTURE_INTENT,
                CaptureRequest.CONTROL_CAPTURE_INTENT_VIDEO_RECORD,
            )
            builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON)
            builder.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, config.fpsRange)
            builder.set(
                CaptureRequest.CONTROL_AF_MODE,
                CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO,
            )
            builder.set(
                CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE,
                CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF,
            )
            builder.set(
                CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE,
                CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF,
            )
            applyZoom(builder, config.cameraId)
            val requests = session.createHighSpeedRequestList(builder.build())
            session.setRepeatingBurst(
                requests,
                object : CameraCaptureSession.CaptureCallback() {
                    override fun onCaptureCompleted(
                        session: CameraCaptureSession,
                        request: CaptureRequest,
                        result: TotalCaptureResult,
                    ) {
                        if (
                            generation != sessionGeneration ||
                            activeConfig != config
                        ) {
                            return
                        }
                        confirmWindow(requestId, result)
                        markCaptureStarted(config)
                    }

                    override fun onCaptureFailed(
                        session: CameraCaptureSession,
                        request: CaptureRequest,
                        failure: CaptureFailure,
                    ) {
                        if (
                            generation != sessionGeneration ||
                            activeConfig != config
                        ) {
                            return
                        }
                        val message = "High-speed capture failed: " +
                            "reason=${failure.reason}, frame=${failure.frameNumber}."
                        if (requestId != revision) return
                        if (window != null) {
                            restoreWide("裁切失败，已请求恢复全景")
                            return
                        }
                        if (!captureRunning) {
                            failCandidate(message)
                        } else {
                            sendError("high_speed_capture_failed", message)
                        }
                    }
                },
                mainHandler,
            )
        } catch (error: Exception) {
            if (window != null) {
                restoreWide("高速裁切不可用，已请求恢复全景")
                return
            }
            failCandidate(error.message ?: "Unable to start high-speed repeating burst.")
        }
    }

    private fun startRepeatingRequest(
        device: CameraDevice,
        session: CameraCaptureSession,
        config: NativeHighSpeedConfig,
        previewSurface: Surface,
        encoderSurface: Surface,
    ) {
        val generation = sessionGeneration
        val requestId = revision
        try {
            val builder = device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD)
            builder.addTarget(previewSurface)
            builder.addTarget(encoderSurface)
            builder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
            builder.set(
                CaptureRequest.CONTROL_CAPTURE_INTENT,
                CaptureRequest.CONTROL_CAPTURE_INTENT_VIDEO_RECORD,
            )
            builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON)
            builder.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, config.fpsRange)
            builder.set(
                CaptureRequest.CONTROL_AF_MODE,
                CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO,
            )
            applyZoom(builder, config.cameraId)
            session.setRepeatingRequest(
                builder.build(),
                object : CameraCaptureSession.CaptureCallback() {
                    override fun onCaptureCompleted(
                        session: CameraCaptureSession,
                        request: CaptureRequest,
                        result: TotalCaptureResult,
                    ) {
                        if (
                            generation != sessionGeneration ||
                            standardSession !== session ||
                            activeConfig != config
                        ) {
                            return
                        }
                        confirmWindow(requestId, result)
                        markCaptureStarted(config)
                    }

                    override fun onCaptureFailed(
                        session: CameraCaptureSession,
                        request: CaptureRequest,
                        failure: CaptureFailure,
                    ) {
                        if (
                            generation != sessionGeneration ||
                            standardSession !== session ||
                            activeConfig != config
                        ) {
                            return
                        }
                        val message = "Standard Camera2 capture failed: " +
                            "reason=${failure.reason}, frame=${failure.frameNumber}."
                        if (requestId != revision) return
                        if (window != null) {
                            restoreWide("裁切失败，已请求恢复全景")
                            return
                        }
                        if (!captureRunning) {
                            failCandidate(message)
                        } else {
                            sendError("standard_capture_failed", message)
                        }
                    }
                },
                mainHandler,
            )
        } catch (error: Exception) {
            if (window != null) {
                restoreWide("高速裁切不可用，已请求恢复全景")
                return
            }
            failCandidate(error.message ?: "Unable to start standard Camera2 repeating request.")
        }
    }

    private fun markCaptureStarted(config: NativeHighSpeedConfig) {
        if (captureRunning || activeConfig != config) {
            return
        }
        captureRunning = true
        captureStarting = false
        previewStarting = false
        previewRunning = true
        activePreviewConfig = NativePreviewConfig(
            cameraId = config.cameraId,
            facing = config.facing,
            size = config.size,
        )
        emit("CameraReady", config.toMap())
        emit(
            "CaptureStarted",
            config.toMap() + mapOf("rollingSeconds" to rollingSeconds),
        )
        emitBufferState()
        pendingStartResult?.success(config.toMap())
        pendingStartResult = null
        sendCameraState(config.cameraId, config.facing)
        mainHandler.removeCallbacks(motionSamplingRunnable)
        mainHandler.postDelayed(motionSamplingRunnable, MOTION_SAMPLE_INTERVAL_MS)
        mainHandler.removeCallbacks(bufferStateRunnable)
        mainHandler.postDelayed(bufferStateRunnable, BUFFER_STATE_INTERVAL_MS)
        mainHandler.removeCallbacks(syncFrameRunnable)
        mainHandler.postDelayed(syncFrameRunnable, SYNC_FRAME_INTERVAL_MS)
        log("Camera", "Capture started")
    }

    private fun failCandidate(message: String) {
        log("Camera", "Candidate failed: $message")
        emitBufferState()
        emitProfileFallbackIfNeeded(message)
        releaseCameraSession()
        releaseEncoder()
        rollingBuffer.clear()
        if (captureStarting && pendingCandidates.isNotEmpty()) {
            tryStartNextCandidate(message)
            return
        }
        val result = pendingStartResult
        pendingStartResult = null
        captureStarting = false
        captureRunning = false
        result?.error("high_speed_start_failed", message, null)
        sendError("high_speed_start_failed", message)
        emitBufferState()
        ensurePreviewSession()
    }

    private fun emitProfileFallbackIfNeeded(reason: String) {
        val current = activeConfig ?: return
        val next = pendingCandidates.firstOrNull() ?: return
        if (
            current.size.width == next.size.width &&
            current.size.height == next.size.height &&
            current.targetFps == next.targetFps
        ) {
            return
        }
        val priorities = captureProfilePriority()
        val currentIndex = priorities.indexOfFirst {
            it.width == current.size.width &&
                it.height == current.size.height &&
                it.fps == current.targetFps
        }
        val nextIndex = priorities.indexOfFirst {
            it.width == next.size.width &&
                it.height == next.size.height &&
                it.fps == next.targetFps
        }
        val skipped = if (currentIndex >= 0 && nextIndex > currentIndex + 1) {
            priorities.subList(currentIndex + 1, nextIndex).map {
                "${it.width}x${it.height}@${it.fps}"
            }
        } else {
            emptyList()
        }
        log(
            "Camera",
            "Fallback ${current.size.width}x${current.size.height}@${current.targetFps} -> " +
                "${next.size.width}x${next.size.height}@${next.targetFps}" +
                if (skipped.isEmpty()) "" else " unavailable=${skipped.joinToString()}",
        )
        emit(
            "ProfileFallback",
            mapOf(
                "from" to "${current.size.width}x${current.size.height}@${current.targetFps}",
                "to" to "${next.size.width}x${next.size.height}@${next.targetFps}",
                "skippedUnavailable" to skipped,
                "reason" to reason,
            ),
        )
    }

    private fun stopCaptureInternal(
        sendStoppedEvent: Boolean,
        resumePreview: Boolean = true,
        keepCameraDevice: Boolean = false,
    ) {
        cancelPendingPreviewCaptureRestart()
        clearFraming()
        val wasActive = captureRunning || captureStarting
        val shouldResumePreview =
            resumePreview && previewRequested && !externalOwnerSuspended && previewView != null
        captureRunning = false
        captureStarting = false
        previewRunning = false
        previewStarting = false
        pendingCandidates.clear()
        pendingStartResult?.error("capture_stopped", "Capture was stopped before startup completed.", null)
        pendingStartResult = null
        mainHandler.removeCallbacks(motionSamplingRunnable)
        mainHandler.removeCallbacks(bufferStateRunnable)
        mainHandler.removeCallbacks(syncFrameRunnable)
        if (shouldResumePreview || keepCameraDevice) {
            releaseCaptureSessions()
        } else {
            releaseCameraSession()
        }
        releaseEncoder()
        rollingBuffer.clear()
        motionDetector.reset()
        activeConfig = null
        clipSaveInFlight = false
        if (sendStoppedEvent && wasActive) {
            emit("CaptureStopped", emptyMap())
        }
        emitBufferState()
        if (shouldResumePreview) {
            ensurePreviewSession()
        }
    }

    private fun releaseCaptureSessions() {
        sessionGeneration += 1L
        try {
            captureSession?.stopRepeating()
        } catch (_: Exception) {
        }
        try {
            captureSession?.close()
        } catch (_: Exception) {
        }
        captureSession = null
        try {
            standardSession?.stopRepeating()
        } catch (_: Exception) {
        }
        try {
            standardSession?.close()
        } catch (_: Exception) {
        }
        standardSession = null
    }

    private fun releaseCameraSession() {
        cameraGeneration += 1L
        releaseCaptureSessions()
        try {
            cameraDevice?.close()
        } catch (_: Exception) {
        }
        cameraDevice = null
        try {
            previewSurface?.release()
        } catch (_: Exception) {
        }
        previewSurface = null
        previewSurfaceTexture = null
        lastRenderedPreviewTexture = null
        activePreviewConfig = null
    }

    private fun releaseEncoder() {
        val codec: MediaCodec?
        val inputSurface: Surface?
        synchronized(codecLock) {
            drainLoopActive = false
            encoderGeneration += 1L
            codec = encoder
            inputSurface = encoderInputSurface
            encoder = null
            encoderInputSurface = null
        }
        try {
            codec?.signalEndOfInputStream()
        } catch (_: Exception) {
        }
        try {
            codec?.stop()
        } catch (_: Exception) {
        }
        try {
            codec?.release()
        } catch (_: Exception) {
        }
        try {
            inputSurface?.release()
        } catch (_: Exception) {
        }
    }

    private fun drainEncoderLoop(generation: Long) {
        val info = MediaCodec.BufferInfo()
        while (true) {
            val codec = synchronized(codecLock) {
                if (!drainLoopActive || encoderGeneration != generation) {
                    return
                }
                encoder
            } ?: return
            val index = try {
                codec.dequeueOutputBuffer(info, 10_000L)
            } catch (_: Exception) {
                return
            }
            when {
                index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                    try {
                        rollingBuffer.setFormat(codec.outputFormat)
                    } catch (_: Exception) {
                    }
                }
                index >= 0 -> {
                    try {
                        val output = codec.getOutputBuffer(index)
                        if (
                            output != null &&
                                info.size > 0 &&
                                info.presentationTimeUs >= 0 &&
                                info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG == 0
                        ) {
                            val pushed = rollingBuffer.addSample(
                                source = output,
                                offset = info.offset,
                                size = info.size,
                                presentationTimeUs = info.presentationTimeUs,
                                flags = info.flags,
                            )
                            if (!pushed) {
                                log(
                                    "RustRing",
                                    "Dropped encoded sample size=${info.size} pts=${info.presentationTimeUs}",
                                )
                            }
                        }
                    } catch (_: Exception) {
                    } finally {
                        try {
                            codec.releaseOutputBuffer(index, false)
                        } catch (_: Exception) {
                        }
                    }
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) {
                        return
                    }
                }
            }
        }
    }

    private fun sampleMotionFrame() {
        if (roomMode || (window != null && confirmedAt == 0L) ||
            android.os.SystemClock.elapsedRealtime() < motionResumeAt) return
        val view = previewView ?: return
        if (!captureRunning || !isPreviewFrameAvailable) {
            return
        }
        val score = motionDetector.process(view) ?: return
        if (!score.triggered) {
            return
        }
        val nowMs = System.currentTimeMillis()
        if (nowMs - lastMotionTriggerMs < MOTION_TRIGGER_DEBOUNCE_MS) {
            return
        }
        lastMotionTriggerMs = nowMs
        val payload = mapOf(
            "score" to score.score,
            "changedRatio" to score.changedRatio,
            "timestampMs" to nowMs,
        )
        emit("MotionDetected", payload)
        saveRollingClip(
            triggerEpochMs = nowMs,
            motionScore = score.score,
            outputFile = nextClipFile(nowMs),
            result = null,
        )
    }

    private fun saveRollingClip(
        triggerEpochMs: Long,
        motionScore: Double,
        outputFile: File,
        result: MethodChannel.Result?,
        withTiming: Boolean = false,
    ) {
        if (clipSaveInFlight) {
            result?.error("clip_save_busy", "A rolling-buffer clip is already being saved.", null)
            return
        }
        val snapshot = rollingBuffer.snapshot()
        if (snapshot == null || snapshot.sampleCount <= 0) {
            val message = "Rolling buffer does not contain encoded video yet."
            result?.error("rolling_buffer_empty", message, null)
            sendError("rolling_buffer_empty", message)
            return
        }
        val lastUs = snapshot.samplePresentationTimeUs(snapshot.sampleCount-1)
        val age = minOf(System.nanoTime()/1000 - lastUs,
            android.os.SystemClock.elapsedRealtimeNanos()/1000 - lastUs)
        val endMs = System.currentTimeMillis() - if (age in 0..500000) age / 1000 else 0L
        clipSaveInFlight = true
        clipSaverExecutor.execute {
            try {
                val saved = NativeClipSaver.save(snapshot, outputFile)
                mainHandler.post {
                    clipSaveInFlight = false
                    if (withTiming) {
                        result?.success(mapOf("path" to saved.file.absolutePath,
                            "start" to endMs - saved.durationMs, "duration" to saved.durationMs))
                    } else result?.success(saved.file.absolutePath)
                    emit(
                        "ClipSaved",
                        mapOf(
                            "path" to saved.file.absolutePath,
                            "durationMs" to saved.durationMs,
                            "frameCount" to saved.frameCount,
                            "triggerEpochMs" to triggerEpochMs,
                            "motionScore" to motionScore,
                            "width" to snapshot.width,
                            "height" to snapshot.height,
                            "fps" to saved.achievedFps,
                            "targetFps" to snapshot.targetFps,
                            "sizeBytes" to saved.file.length(),
                        ),
                    )
                    log(
                        "ClipSaver",
                        "Saved ${saved.file.absolutePath} frames=${saved.frameCount} " +
                            "durationMs=${saved.durationMs} fps=${saved.achievedFps} " +
                            "bytes=${saved.file.length()}",
                    )
                }
            } catch (error: Exception) {
                outputFile.delete()
                mainHandler.post {
                    clipSaveInFlight = false
                    result?.error(
                        "clip_save_failed",
                        error.message ?: "Unable to save high-speed clip.",
                        null,
                    )
                    sendError(
                        "clip_save_failed",
                        error.message ?: "Unable to save high-speed clip.",
                    )
                }
            } finally {
                snapshot.close()
            }
        }
    }

    private fun nextClipFile(epochMs: Long): File {
        val formatter = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US)
        val baseName = "Swing_${formatter.format(Date(epochMs))}"
        var file = File(clipDirectory, "$baseName.mp4")
        var index = 1
        while (file.exists()) {
            file = File(clipDirectory, "${baseName}_$index.mp4")
            index += 1
        }
        return file
    }

    private fun savedClipMaps(): List<Map<String, Any>> {
        return clipDirectory
            .listFiles { file -> file.isFile && file.extension.equals("mp4", ignoreCase = true) }
            .orEmpty()
            .sortedByDescending { it.lastModified() }
            .map { file ->
                mapOf(
                    "path" to file.absolutePath,
                    "displayName" to file.name,
                    "sizeBytes" to file.length(),
                    "createdAtEpochMs" to file.lastModified(),
                )
            }
    }

    private fun getCapabilities(): Map<String, Any> {
        val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val cameras = mutableListOf<Map<String, Any>>()
        for (cameraId in manager.cameraIdList) {
            val characteristics = try {
                manager.getCameraCharacteristics(cameraId)
            } catch (_: Exception) {
                continue
            }
            val facing = characteristics.get(CameraCharacteristics.LENS_FACING)
            val map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            val highSpeedSizes = map?.highSpeedVideoSizes?.toList().orEmpty()
            val highSpeedRanges = map?.highSpeedVideoFpsRanges?.toList().orEmpty()
            val supportsHighSpeed = highSpeedSizes.isNotEmpty() && highSpeedRanges.isNotEmpty()
            val sizePayload = highSpeedSizes.sortedWith(
                compareByDescending<Size> { it.width * it.height }.thenByDescending { it.width },
            ).map { size ->
                val rangesForSize = try {
                    map?.getHighSpeedVideoFpsRangesFor(size)?.toList().orEmpty()
                } catch (_: Exception) {
                    highSpeedRanges
                }
                mapOf(
                    "width" to size.width,
                    "height" to size.height,
                    "fpsRanges" to rangesForSize.map { range ->
                        mapOf("lower" to range.lower, "upper" to range.upper)
                    },
                    "fps" to rangesForSize.map { it.upper }.toSet().sorted(),
                )
            }
            cameras.add(
                mapOf(
                    "cameraId" to cameraId,
                    "lensDirection" to lensDirectionLabel(facing),
                    "supportsHighSpeed" to supportsHighSpeed,
                    "highSpeedVideoSizes" to sizePayload,
                    "highSpeedFpsRanges" to highSpeedRanges.map { range ->
                        mapOf("lower" to range.lower, "upper" to range.upper)
                    },
                ),
            )
        }
        val preferred = selectCaptureCandidates(emptyMap<Any, Any>()).firstOrNull()
        return mapOf(
            "cameras" to cameras,
            "supportsHighSpeed" to cameras.any { it["supportsHighSpeed"] == true },
            "preferred" to (preferred?.toMap() ?: emptyMap<String, Any>()),
            "rollingSeconds" to DEFAULT_ROLLING_SECONDS,
            "codec" to MediaFormat.MIMETYPE_VIDEO_AVC,
        )
    }

    private fun selectCaptureCandidates(
        @Suppress("UNUSED_PARAMETER") args: Map<*, *>,
    ): List<NativeHighSpeedConfig> {
        val priorities = captureProfilePriority()

        val manager = activity.getSystemService(Context.CAMERA_SERVICE) as CameraManager
        val cameraIds = manager.cameraIdList.sortedWith(
            compareBy<String> { cameraId ->
                val facing = try {
                    manager.getCameraCharacteristics(cameraId)
                        .get(CameraCharacteristics.LENS_FACING)
                } catch (_: Exception) {
                    null
                }
                when (facing) {
                    CameraCharacteristics.LENS_FACING_BACK -> 0
                    CameraCharacteristics.LENS_FACING_EXTERNAL -> 1
                    CameraCharacteristics.LENS_FACING_FRONT -> 2
                    else -> 3
                }
            }.thenBy { it },
        )

        val candidates = mutableListOf<NativeHighSpeedConfig>()
        val seen = mutableSetOf<String>()
        for (profile in priorities) {
            val desiredSize = Size(profile.width, profile.height)
            val desiredFps = profile.fps
            for (cameraId in cameraIds) {
                val characteristics = try {
                    manager.getCameraCharacteristics(cameraId)
                } catch (_: Exception) {
                    continue
                }
                val map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
                    ?: continue
                val facing = characteristics.get(CameraCharacteristics.LENS_FACING)
                if (facing != selectedLensFacing) {
                    continue
                }

                if (desiredFps >= 60) {
                    val availableSizes = map.highSpeedVideoSizes?.toList().orEmpty()
                    val size = availableSizes.firstOrNull {
                        it.width == desiredSize.width && it.height == desiredSize.height
                    }
                    if (size != null) {
                        val ranges = try {
                            map.getHighSpeedVideoFpsRangesFor(size).toList()
                        } catch (_: Exception) {
                            map.highSpeedVideoFpsRanges?.toList().orEmpty()
                        }
                        val range = selectRangeForFps(ranges, desiredFps)
                        if (range != null) {
                            val config = NativeHighSpeedConfig(
                                cameraId = cameraId,
                                facing = facing,
                                size = size,
                                fpsRange = range,
                                targetFps = minOf(range.upper, desiredFps),
                                bitrateBps = bitrateFor(size, desiredFps),
                                orientationHintDegrees = videoOrientationHintForCamera(characteristics),
                                constrainedHighSpeed = true,
                            )
                            val key = "${config.cameraId}:${config.size.width}x${config.size.height}:" +
                                "${config.targetFps}:hfr"
                            if (seen.add(key)) {
                                candidates.add(config)
                            }
                        }
                    }
                }

                if (desiredFps <= 60) {
                    val recorderSizes = map.getOutputSizes(MediaRecorder::class.java)
                        ?.toList()
                        .orEmpty()
                    val size = recorderSizes.firstOrNull {
                        it.width == desiredSize.width && it.height == desiredSize.height
                    } ?: continue
                    val ranges = characteristics
                        .get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
                        ?.toList()
                        .orEmpty()
                    val range = selectStandardRangeForFps(ranges, desiredFps) ?: continue
                    val config = NativeHighSpeedConfig(
                        cameraId = cameraId,
                        facing = facing,
                        size = size,
                        fpsRange = range,
                        targetFps = desiredFps,
                        bitrateBps = bitrateFor(size, desiredFps),
                        orientationHintDegrees = videoOrientationHintForCamera(characteristics),
                        constrainedHighSpeed = false,
                    )
                    val key = "${config.cameraId}:${config.size.width}x${config.size.height}:" +
                        "${config.targetFps}:standard"
                    if (seen.add(key)) {
                        candidates.add(config)
                    }
                }
            }
        }
        return candidates
    }

    // A variable 30–120 range can run at preview speed in low light.
    private fun selectRangeForFps(ranges: List<Range<Int>>, desiredFps: Int): Range<Int>? =
        ranges.firstOrNull { it.lower == desiredFps && it.upper == desiredFps }

    private fun selectStandardRangeForFps(ranges: List<Range<Int>>, desiredFps: Int): Range<Int>? =
        ranges.filter { it.upper == desiredFps }.maxByOrNull { it.lower }

    private fun bitrateFor(size: Size, fps: Int): Int {
        val pixels = size.width * size.height
        val base1080p30 = 12_000_000.0
        val scale = (pixels / (1920.0 * 1080.0)) * (fps / 30.0)
        return (base1080p30 * scale).roundToInt().coerceIn(8_000_000, 80_000_000)
    }

    private fun videoOrientationHintForCamera(
        characteristics: CameraCharacteristics,
    ): Int {
        val sensorOrientation =
            characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 0
        val deviceRotation = displayRotationDegrees()
        val facing = characteristics.get(CameraCharacteristics.LENS_FACING)
        return if (facing == CameraCharacteristics.LENS_FACING_FRONT) {
            (sensorOrientation + deviceRotation) % 360
        } else {
            (sensorOrientation - deviceRotation + 360) % 360
        }
    }

    private fun displayRotationDegrees(): Int {
        val rotation = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            activity.display?.rotation ?: Surface.ROTATION_0
        } else {
            @Suppress("DEPRECATION")
            activity.windowManager.defaultDisplay.rotation
        }
        return when (rotation) {
            Surface.ROTATION_0 -> 0
            Surface.ROTATION_90 -> 90
            Surface.ROTATION_180 -> 180
            Surface.ROTATION_270 -> 270
            else -> 0
        }
    }

    private fun emit(type: String, payload: Map<String, Any?>) {
        val event = mutableMapOf<String, Any?>("type" to type)
        event.putAll(payload)
        mainHandler.post {
            eventSink?.success(event)
        }
    }

    private fun sendError(code: String, message: String) {
        emit("Error", mapOf("code" to code, "message" to message))
    }

    private fun log(area: String, message: String) {
        if (debugLogging) {
            Log.d(HIGH_SPEED_TAG, "[$area] $message")
        } else {
            Log.i(HIGH_SPEED_TAG, "[$area] $message")
        }
    }

    private fun emitBufferState() {
        val config = activeConfig
        val targetFps = config?.targetFps ?: 120
        val metrics = rollingBuffer.metrics()
        if (window != null && captureRunning &&
            frameGuard.shouldRestore(metrics.durationUs, metrics.achievedFps, android.os.SystemClock.elapsedRealtime())) {
            restoreWide("帧率偏低，已请求恢复全景")
        }
        val bufferWindowMs = rollingSeconds * 1000
        emit(
            "buffer_state",
            mapOf(
                "buffering" to (captureRunning || captureStarting),
                "completedSegmentCount" to 0,
                "segmentSliceMs" to bufferWindowMs,
                "queueFrameCapacity" to targetFps * rollingSeconds,
                "queueDurationMs" to bufferWindowMs,
                "bufferedFrameCount" to metrics.sampleCount,
                "bufferedDurationMs" to (metrics.durationUs / 1000L),
                "bufferedBytes" to metrics.sizeBytes,
                "keyFrameCount" to metrics.keyFrameCount,
                "videoFpsMode" to when {
                    targetFps >= 120 -> "fps120"
                    targetFps >= 60 -> "fps60"
                    else -> "standard"
                },
                "targetFps" to targetFps.toDouble(),
                "profileWidth" to (config?.size?.width ?: 0),
                "profileHeight" to (config?.size?.height ?: 0),
                "achievedFps" to metrics.achievedFps,
                "highSpeed" to (config?.constrainedHighSpeed == true),
                "segmentRecording" to captureRunning,
                "segmentStarting" to captureStarting,
            ),
        )
    }
}

private object NativeClipSaver {
    fun save(snapshot: RustEncodedBufferSnapshot, outputFile: File): SavedClipResult {
        outputFile.parentFile?.mkdirs()
        if (outputFile.exists()) {
            outputFile.delete()
        }
        if (snapshot.sampleCount <= 0) {
            throw IllegalStateException("Rolling buffer has no keyframe-backed samples.")
        }
        val muxer = MediaMuxer(
            outputFile.absolutePath,
            MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4,
        )
        var muxerStarted = false
        val expectedPtsUs = LongArray(snapshot.sampleCount)
        try {
            snapshot.format.setInteger(MediaFormat.KEY_FRAME_RATE, snapshot.targetFps)
            val trackIndex = muxer.addTrack(snapshot.format)
            muxer.setOrientationHint(snapshot.orientationHintDegrees)
            muxer.start()
            muxerStarted = true
            val firstPtsUs = snapshot.samplePresentationTimeUs(0)
            var previousPtsUs = firstPtsUs
            val info = MediaCodec.BufferInfo()
            val sampleBuffer = ByteBuffer.allocateDirect(snapshot.maxSampleSize)
            for (index in 0 until snapshot.sampleCount) {
                val sampleSize = snapshot.sampleSize(index)
                check(sampleSize > 0) { "Empty encoded sample at $index" }
                val presentationTimeUs = snapshot.samplePresentationTimeUs(index)
                check(index == 0 || presentationTimeUs > previousPtsUs) {
                    "Non-increasing Rust snapshot timestamp at $index"
                }
                val ptsUs = presentationTimeUs - firstPtsUs
                expectedPtsUs[index] = ptsUs
                sampleBuffer.clear()
                val copied = snapshot.copySample(index, sampleBuffer)
                if (copied != sampleSize) {
                    throw IllegalStateException(
                        "Rust snapshot copy mismatch index=$index expected=$sampleSize actual=$copied.",
                    )
                }
                sampleBuffer.position(0)
                sampleBuffer.limit(copied)
                val flags = snapshot.sampleFlags(index) and MediaCodec.BUFFER_FLAG_KEY_FRAME
                info.set(0, copied, ptsUs, flags)
                muxer.writeSampleData(trackIndex, sampleBuffer, info)
                previousPtsUs = presentationTimeUs
            }
        } finally {
            if (muxerStarted) {
                try {
                    muxer.stop()
                } catch (_: Exception) {
                }
            }
            try {
                muxer.release()
            } catch (_: Exception) {
            }
        }
        return inspectSavedClip(outputFile, expectedPtsUs)
    }

    private fun inspectSavedClip(
        outputFile: File,
        expectedPtsUs: LongArray,
    ): SavedClipResult {
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(outputFile.absolutePath)
            val videoTrack = (0 until extractor.trackCount).firstOrNull { index ->
                extractor.getTrackFormat(index)
                    .getString(MediaFormat.KEY_MIME)
                    ?.startsWith("video/") == true
            } ?: throw IllegalStateException("Saved MP4 does not contain a video track.")
            extractor.selectTrack(videoTrack)
            var frameCount = 0
            var firstPtsUs = -1L
            var lastPtsUs = -1L
            while (true) {
                val ptsUs = extractor.sampleTime
                if (ptsUs < 0L) {
                    break
                }
                // MP4 track timescale conversion can round sub-millisecond timestamps.
                check(frameCount < expectedPtsUs.size && ptsUs > lastPtsUs &&
                    abs(ptsUs - expectedPtsUs[frameCount]) <= 1_000L) {
                    "Saved MP4 timestamp mismatch at frame $frameCount ($ptsUs us)"
                }
                if (firstPtsUs < 0L) {
                    firstPtsUs = ptsUs
                }
                lastPtsUs = ptsUs
                frameCount += 1
                if (!extractor.advance()) {
                    break
                }
            }
            if (frameCount <= 0 || firstPtsUs < 0L || lastPtsUs < firstPtsUs) {
                throw IllegalStateException("Saved MP4 video track has no readable samples.")
            }
            if (frameCount != expectedPtsUs.size) {
                throw IllegalStateException(
                    "Saved MP4 sample count mismatch: wrote=${expectedPtsUs.size} read=$frameCount.",
                )
            }
            val durationMs = (lastPtsUs - firstPtsUs) / 1000L
            return SavedClipResult(
                file = outputFile,
                durationMs = durationMs,
                frameCount = frameCount,
                achievedFps = if (frameCount > 1 && lastPtsUs > firstPtsUs) {
                    (frameCount - 1) * 1_000_000.0 / (lastPtsUs - firstPtsUs)
                } else {
                    null
                },
            )
        } finally {
            extractor.release()
        }
    }
}

private data class MotionScore(
    val score: Double,
    val changedRatio: Double,
    val triggered: Boolean,
)

private class NativeMotionDetector(
    private val sampleWidth: Int,
    private val sampleHeight: Int,
    sensitivity: Double,
) {
    private val pixelBuffer = IntArray(sampleWidth * sampleHeight)
    private val previousLuma = IntArray(sampleWidth * sampleHeight)
    private var bitmap: Bitmap? = null
    private var hasPrevious = false
    private var consecutiveHits = 0
    private var sensitivityValue = DEFAULT_SENSITIVITY

    init {
        setSensitivity(sensitivity)
    }

    fun setSensitivity(value: Double) {
        sensitivityValue = value.coerceIn(0.0, 1.0)
    }

    fun reset() {
        hasPrevious = false
        consecutiveHits = 0
    }

    fun process(view: TextureView): MotionScore? {
        val localBitmap = bitmap
            ?.takeIf { !it.isRecycled && it.width == sampleWidth && it.height == sampleHeight }
            ?: Bitmap.createBitmap(sampleWidth, sampleHeight, Bitmap.Config.ARGB_8888).also {
                bitmap = it
            }
        try {
            view.getBitmap(localBitmap)
        } catch (_: Exception) {
            return null
        }
        localBitmap.getPixels(pixelBuffer, 0, sampleWidth, 0, 0, sampleWidth, sampleHeight)

        var changed = 0
        var total = 0
        var diffSum = 0L
        val xStart = sampleWidth / 10
        val xEnd = sampleWidth - xStart
        val yStart = sampleHeight / 8
        val yEnd = sampleHeight - yStart
        var index: Int
        for (y in yStart until yEnd step 2) {
            index = y * sampleWidth + xStart
            for (x in xStart until xEnd step 2) {
                val rgb = pixelBuffer[index]
                val r = rgb shr 16 and 0xff
                val g = rgb shr 8 and 0xff
                val b = rgb and 0xff
                val luma = (r * 30 + g * 59 + b * 11) / 100
                if (hasPrevious) {
                    val diff = abs(luma - previousLuma[index])
                    diffSum += diff.toLong()
                    if (diff > 28) {
                        changed += 1
                    }
                    total += 1
                }
                previousLuma[index] = luma
                index += 2
            }
        }

        if (!hasPrevious || total == 0) {
            hasPrevious = true
            return MotionScore(score = 0.0, changedRatio = 0.0, triggered = false)
        }

        val changedRatio = changed.toDouble() / total.toDouble()
        val averageDiff = diffSum.toDouble() / total.toDouble()
        val ratioThreshold = 0.16 - sensitivityValue * 0.10
        val diffThreshold = 16.0 - sensitivityValue * 8.0
        val hit = changedRatio >= ratioThreshold && averageDiff >= diffThreshold
        consecutiveHits = if (hit) consecutiveHits + 1 else 0
        val score = ((changedRatio / ratioThreshold) * 0.7 + (averageDiff / diffThreshold) * 0.3)
            .coerceIn(0.0, 3.0)
        return MotionScore(
            score = score,
            changedRatio = changedRatio,
            triggered = consecutiveHits >= 2,
        )
    }
}

private fun lensDirectionLabel(facing: Int?): String {
    return when (facing) {
        CameraCharacteristics.LENS_FACING_FRONT -> "front"
        CameraCharacteristics.LENS_FACING_BACK -> "back"
        CameraCharacteristics.LENS_FACING_EXTERNAL -> "external"
        else -> "camera"
    }
}
