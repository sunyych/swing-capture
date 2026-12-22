package com.lumiaiq.swingtv

import android.app.Activity
import android.graphics.Color
import android.graphics.Matrix
import android.os.*
import android.text.InputType
import android.util.Log
import android.view.*
import android.widget.*
import androidx.media3.common.*
import androidx.media3.exoplayer.ExoPlayer
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors
import kotlin.math.abs
import kotlin.math.min

class Receiver : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private val players = mutableListOf<ExoPlayer>()
    private lateinit var stage: LinearLayout
    private lateinit var status: TextView
    private lateinit var form: LinearLayout
    private lateinit var address: EditText
    private lateinit var pin: EditText
    private var generation = 0
    private var token = ""
    private var base = ""
    private var ticket = ""
    private var failed = false
    private var blockedTicket = ""
    private var retries = 0
    private var stopped = false

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        stage = LinearLayout(this).apply { gravity = Gravity.CENTER }
        root.addView(stage, -1, -1)
        form = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER }
        val width = (resources.displayMetrics.widthPixels * .58).toInt()
        form.addView(TextView(this).apply { text = "Swing TV    ·    连接主控手机"; textSize = 26f })
        address = EditText(this).apply {
            hint = "主控地址  192.168.1.20:8765"
            setSingleLine()
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        }
        pin = EditText(this).apply {
            hint = "电视配对码"
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD
        }
        form.addView(address, width, -2)
        form.addView(pin, width, -2)
        form.addView(Button(this).apply {
            text = "连接并自动播放"
            setOnClickListener { pair() }
        }, width, -2)
        root.addView(form,FrameLayout.LayoutParams(-2,-2,Gravity.CENTER))
        status = TextView(this).apply { textSize = 16f; setPadding(32,16,32,16); setTextColor(Color.WHITE) }
        root.addView(status, FrameLayout.LayoutParams(-2,-2,Gravity.BOTTOM or Gravity.START))
        setContentView(root)
        cacheDir.listFiles()?.filter { it.name.startsWith("swing-") }?.forEach { it.delete() }
    }

    private fun pair() {
        val host = address.text.toString().trim().removePrefix("http://").trimEnd('/')
        val code = pin.text.toString()
        if (!Regex("""[0-9.]+(:[0-9]{1,5})?""").matches(host) || code.length != 8) {
            status.text = "请输入手机显示的地址和 8 位电视码"
            return
        }
        base = "http://" + host + if (':' in host) "" else ":8765"
        form.visibility = View.GONE
        status.text = "正在配对…"
        val g = ++generation
        io.execute {
            try {
                val result = request("/pair", JSONObject().put("role","tv").put("pin",code))
                main.post {
                    if (generation == g) {
                        token = result.getString("token")
                        pin.text.clear()
                        poll()
                    }
                }
            } catch (_: Exception) {
                main.post { if (g == generation) disconnect("配对失败，请检查地址和最新电视码") }
            }
        }
    }

    private class Expired : Exception()
    private fun request(path: String, body: JSONObject? = null, file: File? = null): JSONObject {
        require(path.startsWith("/") && !path.startsWith("//"))
        val c = URL(base + path).openConnection() as HttpURLConnection
        try {
            c.connectTimeout = 4000
            c.readTimeout = 12000
            c.instanceFollowRedirects = false
            if (token.isNotEmpty()) c.setRequestProperty("Authorization","Bearer $token")
            if (body != null) {
                c.doOutput = true
                val bytes = body.toString().toByteArray()
                c.setFixedLengthStreamingMode(bytes.size)
                c.outputStream.use { it.write(bytes) }
            }
            if (c.responseCode == 403) throw Expired()
            check(c.responseCode == 200)
            c.inputStream.use { input ->
                if (file == null) return JSONObject(input.bufferedReader().readText())
                require(c.contentLength in 1..134217728)
                file.outputStream().use { check(input.copyTo(it) == c.contentLength.toLong()) }
                return JSONObject()
            }
        } finally { c.disconnect() }
    }

    private fun poll() {
        if (stopped || token.isEmpty()) return
        val g = generation
        val ack = ticket
        status.text = "已连接   ·   等待挥杆   ·   ¼ 倍速 × 3"
        io.execute {
            var downloading = ""
            try {
                if (ack.isNotEmpty()) request("/ack", JSONObject().put("ticket",ack))
                val job = request("/next")
                if (!job.has("ticket")) {
                    main.postDelayed({ if (g == generation) { ticket = ""; poll() } }, 700)
                    return@execute
                }
                downloading = job.getString("ticket")
                val views = job.getJSONArray("views")
                require(views.length() in 1..3)
                main.post { if (g == generation) { ticket = ""; status.text = "正在加载 ${views.length()} 个机位…" } }
                val files = (0 until views.length()).map { i ->
                    val file = File(cacheDir,"swing-$g-$i.mp4")
                    request(views.getJSONObject(i).getString("url"), file=file)
                    file
                }
                main.post { if (g == generation) play(job,files) else files.forEach { it.delete() } }
            } catch (e: Exception) {
                main.postDelayed({
                    if (g == generation) {
                        if (e is Expired) disconnect("请重新配对")
                        else if (downloading.isNotEmpty()) retryOrSkip(downloading)
                        else { status.text = "连接中断，正在重试"; poll() }
                    }
                }, 1800)
            }
        }
    }

    private fun retryOrSkip(id: String) {
        if (blockedTicket != id) {
            blockedTicket = id
            retries = 0
        }
        if (++retries >= 3) {
            ticket = id
            status.text = "片段无法播放，已跳过。可在 iPad 再次点播。"
        } else status.text = "无法下载或解码，正在重试"
        val g = generation
        main.postDelayed({ if (g == generation) poll() }, 3000)
    }

    private fun play(job: JSONObject, files: List<File>) {
        val g = generation
        val views = job.getJSONArray("views")
        val offsets = files.indices.map { views.getJSONObject(it).getLong("offset") }
        val duration = job.getLong("duration")
        val container = LinearLayout(this).apply { gravity = Gravity.CENTER }
        stage.addView(container, -2, -1)
        failed = false
        files.forEachIndexed { i, file ->
            val texture = TextureView(this)
            val w = min(stage.width / files.size, stage.height * 9 / 16)
            container.addView(texture, w, stage.height)
            val player = ExoPlayer.Builder(this).build()
            players.add(player)
            player.setVideoTextureView(texture)
            player.addListener(object : Player.Listener {
                override fun onVideoSizeChanged(videoSize: VideoSize) {
                    if (videoSize.height <= 0) return
                    val aspect = videoSize.width * videoSize.pixelWidthHeightRatio / videoSize.height
                    val ratio = aspect * texture.height / texture.width
                    texture.setTransform(Matrix().apply {
                        setScale(min(1f,ratio),min(1f,1f/ratio),texture.width/2f,texture.height/2f)
                    })
                }
                override fun onPlayerError(error: PlaybackException) {
                    Log.w("SwingTV","Playback failed ${error.errorCodeName}")
                    failed = true
                }
            })
            player.volume = 0f
            player.setPlaybackSpeed(.25f)
            player.setMediaItem(MediaItem.fromUri(android.net.Uri.fromFile(file)), offsets[i])
            player.prepare()
        }
        var pass = 1
        var lastProgress = SystemClock.elapsedRealtime()
        var previous = -1L
        val tick = object : Runnable {
            override fun run() {
                if (g != generation || stopped) return
                val elapsed = players.first().currentPosition - offsets.first()
                if (elapsed > previous) { lastProgress = SystemClock.elapsedRealtime(); previous = elapsed }
                if (failed || SystemClock.elapsedRealtime() - lastProgress > 12000) {
                    releasePlayers()
                    files.forEach { it.delete() }
                    retryOrSkip(job.getString("ticket"))
                    return
                }
                if (elapsed >= duration - 8 || players.any { it.playbackState == Player.STATE_ENDED }) {
                    players.forEach { it.pause() }
                    Log.i("SwingTV","completed pass=$pass views=${players.size}")
                    if (++pass > 3) {
                        releasePlayers()
                        files.forEach { it.delete() }
                        ticket = job.getString("ticket")
                        poll()
                        return
                    }
                    previous = -1L
                    players.forEachIndexed { i,p -> p.seekTo(offsets[i]) }
                } else if (players.all { it.playbackState == Player.STATE_READY }) {
                    status.text = "第 ${job.getInt("number")} 次    ·    ¼ 倍速    $pass / 3"
                    players.forEachIndexed { i,p ->
                        val drift = p.currentPosition - offsets[i] - elapsed
                        if (i > 0 && abs(drift)>55) p.seekTo(offsets[i]+elapsed)
                        if (!p.playWhenReady) p.play()
                    }
                } else players.forEach { it.pause() }
                main.postDelayed(this,40)
            }
        }
        main.post(tick)
    }

    private fun releasePlayers() {
        players.forEach { it.release() }
        players.clear()
        stage.removeAllViews()
    }
    private fun disconnect(message: String) {
        generation++
        token = ""
        ticket = ""
        releasePlayers()
        form.visibility = View.VISIBLE
        status.text = message
    }
    @Deprecated("Remote back")
    override fun onBackPressed() {
        if (form.visibility != View.VISIBLE) disconnect("已断开") else super.onBackPressed()
    }
    override fun onStop() {
        stopped = true
        generation++
        releasePlayers()
        io.execute { cacheDir.listFiles()?.filter { it.name.startsWith("swing-") }?.forEach { it.delete() } }
        super.onStop()
    }
    override fun onStart() {
        super.onStart()
        stopped = false
        if (token.isNotEmpty()) poll() else form.visibility = View.VISIBLE
    }
    override fun onDestroy() {
        io.shutdownNow()
        super.onDestroy()
    }
}
