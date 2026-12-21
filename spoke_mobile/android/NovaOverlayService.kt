package com.nova.agentos

import android.app.Service
import android.content.Context
import android.content.Intent
import android.graphics.PixelFormat
import android.media.AudioManager
import android.media.MediaRecorder
import android.os.Build
import android.os.IBinder
import android.view.*
import android.widget.*
import kotlinx.coroutines.*
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.asRequestBody
import org.json.JSONObject
import java.io.File

class NovaOverlayService : Service() {
    private lateinit var wm: WindowManager
    private lateinit var hudView: View
    private lateinit var params: WindowManager.LayoutParams
    private var recorder: MediaRecorder? = null
    private var recording = false
    private var tempAudio: File? = null
    private val scope = CoroutineScope(Dispatchers.Main + SupervisorJob())

    companion object {
        // Base URL of the N.O.V.A. Neural Hub. Used as the default when no
        // override is set; can be overridden at runtime via SharedPreferences
        // key "hub_base_url" in "nova_prefs".
        const val HUB_BASE_URL = "https://nova-agent-hub.onrender.com"
    }

    private val hubBaseUrl: String
        get() {
            val prefs = getSharedPreferences("nova_prefs", Context.MODE_PRIVATE)
            return prefs.getString("hub_base_url", NovaOverlayService.HUB_BASE_URL) ?: NovaOverlayService.HUB_BASE_URL
        }

    private val hubDecodeUrl: String
        get() = hubBaseUrl + "/api/decode?response_format=json"
    private val accessToken: String = ""

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        wm = getSystemService(WINDOW_SERVICE) as WindowManager
        val overlayType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else @Suppress("DEPRECATION") WindowManager.LayoutParams.TYPE_PHONE

        params = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            overlayType,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
            PixelFormat.TRANSLUCENT
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = 40; y = 260
        }

        hudView = LayoutInflater.from(this).inflate(R.layout.nova_hud_overlay, null)
        bindHudControls()
        wm.addView(hudView, params)
    }

    private fun bindHudControls() {
        val orb = hudView.findViewById<ImageView>(R.id.novaOrb)
        val arcMenu = hudView.findViewById<LinearLayout>(R.id.orbitalMenu)
        val btnMic = hudView.findViewById<Button>(R.id.btnCapture)
        val btnVolUp = hudView.findViewById<Button>(R.id.btnVolUp)
        val btnVolDn = hudView.findViewById<Button>(R.id.btnVolDn)
        val btnHome = hudView.findViewById<Button>(R.id.btnHome)
        val cardText = hudView.findViewById<TextView>(R.id.tvTelemetry)
        val audioMgr = getSystemService(Context.AUDIO_SERVICE) as AudioManager

        orb.setOnTouchListener(object : View.OnTouchListener {
            private var ix = 0; private var iy = 0; private var tx = 0f; private var ty = 0f
            override fun onTouch(v: View, e: MotionEvent): Boolean {
                when (e.action) {
                    MotionEvent.ACTION_DOWN -> { ix = params.x; iy = params.y; tx = e.rawX; ty = e.rawY; return true }
                    MotionEvent.ACTION_MOVE -> {
                        params.x = ix + (e.rawX - tx).toInt()
                        params.y = iy + (e.rawY - ty).toInt()
                        wm.updateViewLayout(hudView, params); return true
                    }
                    MotionEvent.ACTION_UP -> {
                        if (kotlin.math.abs(e.rawX - tx) < 12 && kotlin.math.abs(e.rawY - ty) < 12) {
                            arcMenu.visibility = if (arcMenu.visibility == View.VISIBLE) View.GONE else View.VISIBLE
                        }
                        return true
                    }
                }
                return false
            }
        })

        btnVolUp.setOnClickListener { audioMgr.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_RAISE, AudioManager.FLAG_SHOW_UI) }
        btnVolDn.setOnClickListener { audioMgr.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_LOWER, AudioManager.FLAG_SHOW_UI) }
        btnHome.setOnClickListener {
            startActivity(Intent(Intent.ACTION_MAIN).apply { addCategory(Intent.CATEGORY_HOME); flags = Intent.FLAG_ACTIVITY_NEW_TASK })
        }

        btnMic.setOnClickListener {
            if (!recording) {
                tempAudio = File(cacheDir, "nova_${System.currentTimeMillis()}.m4a")
                recorder = MediaRecorder().apply {
                    setAudioSource(MediaRecorder.AudioSource.MIC)
                    setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
                    setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
                    setAudioSamplingRate(16000)
                    setOutputFile(tempAudio!!.absolutePath)
                    prepare(); start()
                }
                recording = true
                btnMic.text = "STOP"
            } else {
                recording = false
                recorder?.apply { stop(); release() }; recorder = null
                btnMic.text = "MIC"
                transmitToHub(tempAudio!!, cardText, audioMgr)
            }
        }
    }

    private fun transmitToHub(file: File, cardText: TextView, audioMgr: AudioManager) {
        cardText.visibility = View.VISIBLE
        cardText.text = "◈ N.O.V.A. DECODING..."
        scope.launch(Dispatchers.IO) {
            try {
                val body = MultipartBody.Builder().setType(MultipartBody.FORM)
                    .addFormDataPart("platform", "android")
                    .addFormDataPart("file", file.name, file.asRequestBody("audio/mp4".toMediaType()))
                    .build()
                val requestBuilder = Request.Builder().url(hubDecodeUrl).post(body)
                if (accessToken.isNotBlank()) {
                    requestBuilder.header("Authorization", "Bearer $accessToken")
                }
                val res = OkHttpClient().newCall(requestBuilder.build()).execute()
                val bodyText = res.body?.string() ?: "{}"
                if (!res.isSuccessful) {
                    val errorJson = try { JSONObject(bodyText) } catch (_: Exception) { JSONObject() }
                    throw IllegalStateException(errorJson.optString("detail", "Hub returned HTTP ${res.code}"))
                }
                val json = JSONObject(bodyText)
                val display = json.optString("formatted_display", "No response")
                val cmd = json.optString("spoke_command", "none")

                withContext(Dispatchers.Main) {
                    cardText.text = display
                    if (cmd == "volume_up") audioMgr.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_RAISE, AudioManager.FLAG_SHOW_UI)
                    if (cmd == "volume_down") audioMgr.adjustStreamVolume(AudioManager.STREAM_MUSIC, AudioManager.ADJUST_LOWER, AudioManager.FLAG_SHOW_UI)
                }
            } catch (e: Exception) {
                withContext(Dispatchers.Main) { cardText.text = "Link Error: ${e.message}" }
            } finally {
                file.delete()
            }
        }
    }

    override fun onDestroy() {
        if (recording) {
            recorder?.apply { stop(); release() }
            recorder = null
            recording = false
        }
        if (::wm.isInitialized && ::hudView.isInitialized) {
            wm.removeView(hudView)
        }
        scope.cancel()
        super.onDestroy()
    }
}