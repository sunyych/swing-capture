package com.lumiaiq.MotionCapture

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Color
import android.os.Handler
import android.os.Looper
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import com.google.mlkit.vision.pose.Pose
import com.google.mlkit.vision.pose.PoseLandmark
import io.flutter.plugin.common.MethodChannel
import java.io.File
import java.security.KeyStore
import java.util.concurrent.Executors
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlin.math.*

internal data class Occupant(val x: Float, val height: Float, val rgb: List<Int>) {
    fun differs(other: Occupant): Boolean =
        rgb.indices.sumOf { abs(rgb[it] - other.rgb[it]) } > 175 ||
            abs(height - other.height) > max(height, other.height) * .4f
}

// Require sustained evidence from the center of the hitting area, independent
// of face visibility. A short disappearance cannot establish a new visit.
internal class ZoneTracker {
    private var current: Occupant? = null
    private var candidate: Occupant? = null
    private var since = 0L
    private var seen = 0L
    private var count = 0
    private var vacated = false
    private var lastChange = -10000L

    fun update(t: Long, p: Occupant?): Boolean {
        if (current != null && t - seen > 3500) vacated = true
        if (p == null || p.x !in .25f.. .75f || p.height !in .11f.. .59f) {
            candidate = null
            return false
        }
        val gap = t - seen
        seen = t
        if (!vacated && current?.differs(p) == false) {
            candidate = null
            return false
        }
        val old = candidate
        if (old == null || old.differs(p) || abs(old.x - p.x) > .09f || gap > 600) {
            candidate = p
            since = t
            count = 1
            return false
        }
        val delay = if (current == null || vacated) 1600L else 4500L
        if (++count < 7 || t - since < delay || t - lastChange < 5000) return false
        current = p
        lastChange = t
        candidate = null
        vacated = false
        return true
    }
}

internal class RoomIdentity(context: Context) {
    private val vault = FaceVault(File(context.noBackupFilesDir, "visits"))
    private val worker = Executors.newSingleThreadExecutor()
    private val ui = Handler(Looper.getMainLooper())
    private var tracker = ZoneTracker()
    private var generation = 0
    private var enabled = false
    private var faces = false
    lateinit var channel: MethodChannel

    fun configure(active: Boolean, consent: Boolean) {
        generation++
        tracker = ZoneTracker()
        enabled = active
        faces = active && consent
    }
    fun erase(result: MethodChannel.Result) {
        generation++
        faces = false
        worker.execute {
            val ok = runCatching { vault.erase() }.isSuccess
            ui.post { result.success(ok) }
        }
    }
    fun close() {
        configure(false,false)
        worker.shutdown()
    }

    fun observe(pose: Pose, frame: Bitmap, rotation: Int, time: Long) {
        if (!enabled) return
        fun point(id: Int) = pose.getPoseLandmark(id)?.takeIf { it.inFrameLikelihood > .65f }?.position
        val shoulders = listOfNotNull(point(PoseLandmark.LEFT_SHOULDER), point(PoseLandmark.RIGHT_SHOULDER))
        val hips = listOfNotNull(point(PoseLandmark.LEFT_HIP), point(PoseLandmark.RIGHT_HIP))
        if (shoulders.size != 2 || hips.size != 2) {
            tracker.update(time,null)
            return
        }
        val w = if (rotation % 180 == 0) frame.width else frame.height
        val h = if (rotation % 180 == 0) frame.height else frame.width
        fun pixel(x: Float, y: Float): Int {
            val i = x.toInt().coerceIn(0,w-1)
            val j = y.toInt().coerceIn(0,h-1)
            return when(rotation) {
                90 -> frame.getPixel(j,w-1-i)
                180 -> frame.getPixel(w-1-i,h-1-j)
                270 -> frame.getPixel(h-1-j,i)
                else -> frame.getPixel(i,j)
            }
        }
        val cx = (shoulders + hips).sumOf { it.x.toDouble() }.toFloat() / 4
        val y = shoulders.sumOf { it.y.toDouble() }.toFloat()/2
        val length = hips.sumOf { it.y.toDouble() }.toFloat()/2 - y
        val colors = List(15) { i -> pixel(cx + (i%3-1)*length*.08f,y+length*(.2f+i/3*.11f)) }
        val rgb = listOf(colors.map(Color::red),colors.map(Color::green),colors.map(Color::blue)).map { it.sorted()[7] }
        if (!tracker.update(time,Occupant(cx/w,length/h,rgb))) return
        val epoch = generation
        val left = point(PoseLandmark.LEFT_EYE)
        val right = point(PoseLandmark.RIGHT_EYE)
        val nose = point(PoseLandmark.NOSE)
        val patch = if (faces && left!=null && right!=null && nose!=null) {
            val dx = left.x - right.x
            val dy = left.y - right.y
            val ex = (left.x + right.x)/2
            val ey = (left.y + right.y)/2
            val d = hypot(dx,dy)
            if (d < 10 || abs(nose.x-ex) > d*.36 || abs(dy)>d*.45 ||
                ex < d || ex+d>=w || ey<d*.7 || ey+d*1.5>=h) null
            else IntArray(32*32) { i ->
                val u = (i%32-16)/17f
                val v = (i/32-10)/17f
                val c = pixel(ex + u*dx - v*dy, ey + u*dy + v*dx)
                (77*Color.red(c)+150*Color.green(c)+29*Color.blue(c)) shr 8
            }
        } else null
        // Flutter commits the group before any descriptor extraction or search.
        channel.invokeMethod("enter", null, object : MethodChannel.Result {
            override fun success(result: Any?) {
                val id = result as? String ?: return
                if (generation!=epoch || patch==null) return
                worker.execute {
                    val match = runCatching { vault.identify(id,patch) }.getOrNull()
                    patch.fill(0)
                    ui.post {
                        if (generation==epoch && match!=null) {
                            channel.invokeMethod("suggest", mapOf("id" to id,"old" to match))
                        }
                    }
                }
            }
            override fun error(code: String,message: String?,details: Any?) = Unit
            override fun notImplemented() = Unit
        })
    }
}

// Spatial local binary pattern histograms, deliberately used for suggestions only.
internal fun faceFeatures(gray: IntArray): ByteArray? {
    if (gray.max()-gray.min()<48) return null
    val bins = ByteArray(4*4*256)
    val neighbors = intArrayOf(-33,-32,-31,1,33,32,31,-1)
    for (y in 1..30) for (x in 1..30) {
        val i = 32*y+x
        var code=0
        for (k in neighbors.indices) if (gray[i+neighbors[k]]>gray[i]+2) code=code or (1 shl k)
        val index = (y/8*4+x/8)*256+code
        bins[index]=(bins[index]+1).toByte()
    }
    return bins
}

private class FaceVault(private val folder: File) {
    private val alias = "swing-room-local"
    private fun store() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
    fun erase() {
        store().deleteEntry(alias)
        check(!folder.exists() || folder.deleteRecursively())
    }
    private fun key(): SecretKey {
        val existing = store().getKey(alias,null) as? SecretKey
        if (existing!=null) return existing
        return KeyGenerator.getInstance("AES","AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        }.generateKey()
    }
    fun identify(id: String, gray: IntArray): String? {
        require(id.matches(Regex("[0-9a-f]{32}")))
        val feature = faceFeatures(gray) ?: return null
        val key = key()
        folder.mkdirs()
        val scores = folder.listFiles().orEmpty().mapNotNull { f ->
            runCatching {
                val data=f.readBytes()
                val cipher=Cipher.getInstance("AES/GCM/NoPadding")
                cipher.init(Cipher.DECRYPT_MODE,key,GCMParameterSpec(128,data,0,12))
                cipher.updateAAD(f.name.toByteArray())
                val other=cipher.doFinal(data,12,data.size-12)
                f.name to feature.indices.sumOf { min(feature[it].toInt(),other[it].toInt()) }/900.0
            }.getOrNull()
        }.sortedByDescending { it.second }
        val cipher=Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE,key)
        cipher.updateAAD(id.toByteArray())
        File(folder,id).writeBytes(cipher.iv+cipher.doFinal(feature))
        val best=scores.firstOrNull() ?: return null
        return best.first.takeIf { best.second>=.60 && best.second-(scores.getOrNull(1)?.second?:0.0)>.045 }
    }
}
