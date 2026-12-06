package dev.gesture

import android.Manifest.permission.*
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.os.Looper
import android.text.InputType
import android.util.Log
import android.widget.*
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.lifecycle.lifecycleScope
import com.sensorbio.sensorbiosdk.SB_OfflineModeException
import com.sensorbio.sensorbiosdk.SensorBioSDK
import com.sensorbio.sensorbiosdk.datatypes.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.text.SimpleDateFormat
import java.util.concurrent.TimeUnit
import java.time.Instant
import java.util.Date
import java.util.Locale
import java.util.UUID

class MainActivity : ComponentActivity() {
    private lateinit var phoneMotion: PhoneMotion
    private lateinit var panel: LinearLayout
    private lateinit var devices: LinearLayout
    private lateinit var sensorBioCredential: EditText
    private lateinit var sensorBioCredentialType: Spinner
    private lateinit var sensorBioSdkKeyId: EditText
    private lateinit var sensorBioUserId: EditText
    private lateinit var homeAssistantUrl: EditText
    private lateinit var homeAssistantToken: EditText
    private lateinit var status: TextView
    private lateinit var liveSummary: TextView
    private lateinit var activityLog: TextView
    private lateinit var pairStatus: TextView
    private lateinit var gestureLog: TextView
    private val sensorBioHttpClient = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .build()
    private var spotCheck: Job? = null
    private var autoSync: Job? = null
    private var monitorCycle = 0
    private val recent = ArrayDeque<String>()
    private val traceLines = ArrayDeque<String>()
    private val timeFmt = SimpleDateFormat("HH:mm:ss", Locale.US)
    private var busy = false
    private var signedIn = false
    private var collectSyncedPages = false
    private var offlineModeState: String = "unknown (tap Check wristband status)"
    private var lastSyncSummary: String = "none yet"
    private var lastPacketsSummary: String = "none yet"
    private val gestureProcessor = WristGestureProcessor()
    private var needsPermissionAction: (() -> Unit)? = null
    private val homeAssistantToggleLock = Mutex()
    private val phoneFlipActionGate = PhoneFlipActionGate(PHONE_FLIP_COOLDOWN_MS)
    private val permissions = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        val action = needsPermissionAction
        needsPermissionAction = null
        if (it.values.all { allowed -> allowed }) action?.invoke()
        else status.text = "Bluetooth permission is needed to work with the band."
    }

    private fun withBluetooth(action: () -> Unit) {
        val required = if (Build.VERSION.SDK_INT >= 31) arrayOf(BLUETOOTH_SCAN, BLUETOOTH_CONNECT)
                       else arrayOf(ACCESS_FINE_LOCATION)
        if (required.all { checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }) action()
        else {
            needsPermissionAction = action
            permissions.launch(required)
        }
    }

    private fun button(label: String, parent: LinearLayout = panel, action: () -> Unit) {
        parent.addView(Button(this).apply { text = label; setOnClickListener { action() } })
    }

    private suspend fun mintSensorBioSdkToken(): JSONObject {
        val credential = sensorBioCredential.text.toString().trim()
        if (credential.isBlank()) {
            sensorBioCredential.error = "Enter your Sensor Bio API or SDK key"
            throw IllegalStateException("Enter your Sensor Bio API or SDK key.")
        }
        val userId = sensorBioUserId.text.toString().trim()
        if (userId.isBlank()) {
            sensorBioUserId.error = "Enter a stable wearer ID"
            throw IllegalStateException("Enter a stable wearer ID.")
        }
        val useSdkKey = sensorBioCredentialType.selectedItemPosition == SDK_KEY_OPTION
        val payload = JSONObject()
        if (!useSdkKey) {
            val sdkKeyId = sensorBioSdkKeyId.text.toString().trim()
            if (sdkKeyId.isNotBlank()) payload.put("sdk_key_id", sdkKeyId)
        }
        val scheme = if (useSdkKey) "SDKKey" else "APIKey"
        getPreferences(MODE_PRIVATE).edit().putString(PREF_USER_ID, userId).apply()

        val request = Request.Builder()
            .url(SENSORBIO_TOKEN_URL)
            .header("Authorization", "$scheme $credential")
            .header("Accept", "application/json")
            .post(payload.toString().toRequestBody("application/json; charset=utf-8".toMediaType()))
            .build()
        val response = withContext(Dispatchers.IO) {
            sensorBioHttpClient.newCall(request).execute().use { result ->
                val responseBody = result.body?.string().orEmpty()
                if (!result.isSuccessful) {
                    val protocol = if (result.protocol == Protocol.HTTP_2) "HTTP/2" else result.protocol.toString()
                    val detail = responseBody.take(300).replace(Regex("\\s+"), " ").trim()
                    throw IOException(
                        "Sensor Bio token exchange returned HTTP ${result.code} over $protocol" +
                            if (detail.isBlank()) "." else ": $detail"
                    )
                }
                JSONObject(responseBody)
            }
        }
        return JSONObject()
            .put("organization_id", response.getString("organization_id"))
            .put("sdk_token", response.getString("sdk_token"))
            .put("user_id", userId)
    }

    private suspend fun homeAssistantRequest(path: String, method: String, body: JSONObject? = null): String {
        val baseUrl = try {
            HomeAssistantEndpoint.normalize(homeAssistantUrl.text.toString())
        } catch (e: IllegalArgumentException) {
            homeAssistantUrl.error = e.message
            throw e
        }
        val accessToken = homeAssistantToken.text.toString().trim()
        if (accessToken.isBlank()) {
            throw IllegalStateException("Enter a Home Assistant long-lived access token.")
        }
        getPreferences(MODE_PRIVATE).edit().putString(PREF_HOME_ASSISTANT_URL, baseUrl).apply()

        return withContext(Dispatchers.IO) {
            val connection = URL("$baseUrl$path").openConnection() as HttpURLConnection
            try {
                connection.requestMethod = method
                connection.connectTimeout = 10_000
                connection.readTimeout = 10_000
                connection.setRequestProperty("Authorization", "Bearer $accessToken")
                connection.setRequestProperty("Content-Type", "application/json")
                if (body != null) {
                    connection.doOutput = true
                    connection.outputStream.bufferedWriter(Charsets.UTF_8).use { writer ->
                        writer.write(body.toString())
                    }
                }

                val responseCode = connection.responseCode
                val responseBody = (if (responseCode in 200..299) {
                    connection.inputStream
                } else {
                    connection.errorStream
                })?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
                if (responseCode !in 200..299) {
                    throw IOException(
                        "Home Assistant returned HTTP $responseCode" +
                            if (responseBody.isBlank()) "" else ": ${responseBody.take(500)}"
                    )
                }
                responseBody
            } finally {
                connection.disconnect()
            }
        }
    }

    private suspend fun homeAssistantLightIsOn(): Boolean {
        val response = homeAssistantRequest("/api/states/$LIGHT_ENTITY", "GET")
        return when (JSONObject(response).getString("state")) {
            "on" -> true
            "off" -> false
            else -> throw IOException("Home Assistant returned an unexpected light state.")
        }
    }

    private suspend fun setHomeAssistantLight(turnOn: Boolean) {
        val service = if (turnOn) "turn_on" else "turn_off"
        homeAssistantRequest(
            "/api/services/light/$service",
            "POST",
            JSONObject().put("entity_id", LIGHT_ENTITY),
        )
    }

    private suspend fun turnOnHomeAssistantLight() {
        homeAssistantToggleLock.withLock {
            setHomeAssistantLight(turnOn = true)
        }
    }

    private fun toggleHomeAssistantLightFromPhoneFlip() {
        if (!phoneFlipActionGate.tryStart(android.os.SystemClock.elapsedRealtime())) {
            trace("Phone flip ignored · previous light action is running or cooling down")
            return
        }
        Toast.makeText(this, "Phone flip detected · checking the light", Toast.LENGTH_SHORT).show()
        lifecycleScope.launch {
            try {
                homeAssistantToggleLock.withLock {
                    val turnOn = !homeAssistantLightIsOn()
                    val action = if (turnOn) "ON" else "OFF"
                    status.text = "Switching lights $action from phone flip…"
                    Toast.makeText(this@MainActivity, "Switching lights $action", Toast.LENGTH_SHORT).show()
                    trace("Phone flip detected · switching lights $action")
                    setHomeAssistantLight(turnOn)
                    status.text = "Lights turned $action from phone flip."
                    trace("Phone flip · lights turned $action")
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val error = e.localizedMessage ?: e.javaClass.simpleName
                status.text = "Phone flip · Home Assistant failed: $error"
                Toast.makeText(this@MainActivity, "Could not switch the lights", Toast.LENGTH_SHORT).show()
                trace("Phone flip · Home Assistant failed: $error")
            } finally {
                phoneFlipActionGate.finish(android.os.SystemClock.elapsedRealtime())
            }
        }
    }

    private fun trace(message: String) {
        val line = "[${timeFmt.format(Date())}] $message"
        if (Looper.myLooper() == Looper.getMainLooper()) {
            appendTrace(line)
        } else {
            runOnUiThread { appendTrace(line) }
        }
    }

    private fun appendTrace(line: String) {
        traceLines.addFirst(line)
        while (traceLines.size > 30) traceLines.removeLast()
        activityLog.text = traceLines.joinToString("\n")
        refreshLiveSummary()
    }

    private fun refreshLiveSummary() {
        val syncing = SensorBioSDK.deviceSyncing.value
        val pct = SensorBioSDK.percentSynced.value
        val unuploaded = SensorBioSDK.haveUnuploadedPackets.value
        val monitorState = if (autoSync?.isActive == true) {
            "RUNNING (cycle #$monitorCycle, every ${SYNC_INTERVAL_MS / 1000}s · BLE batch sync, NOT live IMU stream)"
        } else {
            "STOPPED"
        }
        liveSummary.text = buildString {
            appendLine("Live monitor: $monitorState")
            appendLine("BLE syncing: $syncing ($pct%) · Unuploaded queued: $unuploaded")
            appendLine("Offline mode: $offlineModeState")
            appendLine("Last syncCompleted: $lastSyncSummary")
            append("Last getDevicePackets: $lastPacketsSummary")
        }
    }

    private fun noteEvents(events: List<BandGestureEvent>) {
        for (event in events) {
            recent.addFirst("${event.event} ${event.direction.orEmpty()}".trim())
        }
        while (recent.size > 6) recent.removeLast()
        if (recent.isNotEmpty()) gestureLog.text = "Recent gestures: " + recent.joinToString("  ·  ")
    }

    /** Each segment is [sampleCount, x, y, z] in m/s². */
    private suspend fun postDemo(label: String, segments: List<DoubleArray>) {
        val total = segments.sumOf { it[0].toInt() }
        val start = System.currentTimeMillis() - total * 20L
        val rows = StringBuilder()
        var i = 0
        for (segment in segments) {
            repeat(segment[0].toInt()) {
                rows.append((start + i * 20L) * 1_000_000L).append(',').append(segment[1]).append(',')
                    .append(segment[2]).append(',').append(segment[3]).append('\n')
                i++
            }
        }
        val result = WristGestureProcessor().processPage(
            serial = "demo-${UUID.randomUUID()}",
            end = true,
            streams = mapOf("imu" to ImuStream("ts(ns),x,y,z", rows.toString())),
        )
        noteEvents(result.events)
        status.text = "$label: ${result.events.size} gesture(s) detected locally"
    }

    private fun runAction(task: suspend () -> Unit) {
        if (busy) return
        busy = true
        lifecycleScope.launch {
            try { task() }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) {
                val msg = e.localizedMessage ?: "Request failed"
                status.text = msg
                trace("Action error: $msg")
            } finally { busy = false }
        }
    }

    private suspend fun probeOfflineMode(): String {
        if (!signedIn) return "unknown (sign in first)"
        return try {
            SensorBioSDK.fetchSleepSessions(Instant.now())
            "OFF (server read succeeded -> SDK uploads raw packets to cloud instead of keeping them for getDevicePackets)"
        } catch (e: CancellationException) {
            throw e
        } catch (_: SB_OfflineModeException) {
            "ON (raw packets stay on phone for getDevicePackets)"
        } catch (e: Exception) {
            "unknown (${e.javaClass.simpleName}: ${e.localizedMessage ?: "error"})"
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        panel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(32, 64, 32, 40)
        }
        setContentView(ScrollView(this).apply { addView(panel) })
        panel.addView(TextView(this).apply { text = "Band Gesture"; textSize = 28f })
        panel.addView(TextView(this).apply {
            text = "Sensor Bio sign-in runs directly on this phone. Enter a key; it is not saved."
        })
        sensorBioCredentialType = Spinner(this).apply {
            adapter = ArrayAdapter(
                this@MainActivity,
                android.R.layout.simple_spinner_item,
                arrayOf("Organization API key", "SDK key"),
            ).also { it.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item) }
        }
        panel.addView(sensorBioCredentialType)
        sensorBioCredential = EditText(this).apply {
            hint = "Sensor Bio API key or SDK key"
            setSingleLine()
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            isSaveEnabled = false
        }
        panel.addView(sensorBioCredential)
        sensorBioSdkKeyId = EditText(this).apply {
            hint = "SDK key ID (optional for organization API key)"
            setSingleLine()
            isSaveEnabled = false
        }
        panel.addView(sensorBioSdkKeyId)
        sensorBioUserId = EditText(this).apply {
            hint = "Stable Sensor Bio wearer ID"
            setSingleLine()
            setText(getPreferences(MODE_PRIVATE).getString(PREF_USER_ID, ""))
        }
        panel.addView(sensorBioUserId)
        homeAssistantUrl = EditText(this).apply {
            hint = "Home Assistant URL (e.g. http://192.168.1.50:8123)"
            setSingleLine()
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setText(getPreferences(MODE_PRIVATE).getString(PREF_HOME_ASSISTANT_URL, ""))
            isSaveEnabled = false
        }
        panel.addView(homeAssistantUrl)
        homeAssistantToken = EditText(this).apply {
            hint = "Home Assistant long-lived access token"
            setSingleLine()
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            isSaveEnabled = false
        }
        panel.addView(homeAssistantToken)
        status = TextView(this).also { panel.addView(it) }
        val phoneReadout = TextView(this)
        phoneMotion = PhoneMotion(
            getSystemService(SENSOR_SERVICE) as android.hardware.SensorManager,
            display = { phoneReadout.text = it },
            onFlip = ::toggleHomeAssistantLightFromPhoneFlip,
        )
        button("Start phone tilt and flip detection") { phoneMotion.start() }
        button("Stop phone sensor detection") { phoneMotion.stop() }
        panel.addView(phoneReadout)
        val g = 9.80665
        button("Test 90° tilt · synthetic samples") { runAction {
            postDemo("Tilt demo", listOf(doubleArrayOf(65.0, 0.0, 0.0, g), doubleArrayOf(55.0, g, 0.0, 0.0)))
        } }
        button("Test flick · synthetic samples") { runAction {
            postDemo("Flick demo", listOf(doubleArrayOf(50.0, 0.0, 0.0, g), doubleArrayOf(3.0, 1.5 * g, 0.0, g),
                doubleArrayOf(3.0, -g, 0.0, g), doubleArrayOf(50.0, 0.0, 0.0, g)))
        } }
        gestureLog = TextView(this).also { panel.addView(it) }
        button("Sign in with Sensor Bio") { runAction {
            status.text = "Signing in…"
            trace("Requesting short-lived Sensor Bio SDK credentials directly from Sensor Bio…")
            val auth = mintSensorBioSdkToken()
            SensorBioSDK.sdkCredentials = SB_SDKCredentials(organizationId = auth.getString("organization_id"),
                                                           sdkToken = auth.getString("sdk_token"))
            val result = SensorBioSDK.registerUser(userId = auth.getString("user_id"))
            signedIn = result is SB_RegisterUserOutcome.Success
            if (result is SB_RegisterUserOutcome.Failed) {
                status.text = "Sign-in failed: ${result.code}"
                trace("Sign-in failed: ${result.code}")
            } else {
                sensorBioCredential.text.clear()
                offlineModeState = probeOfflineMode()
                status.text = "Signed in · Offline mode: $offlineModeState"
                trace("Signed in · org=${SensorBioSDK.organization.value?.orgName ?: auth.getString("organization_id")} · offlineMode=$offlineModeState")
            }
        } }
        button("Connect band") { withBluetooth {
            if (signedIn) SensorBioSDK.beginPairing() else status.text = "Sign in first."
        } }
        devices = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        panel.addView(devices)
        pairStatus = TextView(this).also { panel.addView(it) }
        val optical = TextView(this)
        panel.addView(optical)
        button("Record 60 s · live band optical signal") { withBluetooth {
            if (!signedIn || !SensorBioSDK.isFullyConfigured.value) {
                optical.text = "Sign in and connect the wristband first."
            } else if (spotCheck?.isActive != true) {
                spotCheck = lifecycleScope.launch {
                    optical.text = "Waiting for wristband optical samples…"
                    trace("Waiting for wristband optical samples…")
                    var count = 0L
                    var refreshed = -1000L
                    var lastSampleTime = android.os.SystemClock.elapsedRealtime()
                    var noDataLogged = false
                    var lightsOffLogged = false

                    val watchdog = launch {
                        while (isActive) {
                            delay(500)
                            val elapsed = android.os.SystemClock.elapsedRealtime() - lastSampleTime
                            if (elapsed > 10000) {
                                if (!lightsOffLogged) {
                                    lightsOffLogged = true
                                    val msg = "Switching the lights ON"
                                    optical.text = msg
                                    trace(msg)
                                    try {
                                        turnOnHomeAssistantLight()
                                        optical.text = "No optical data for 10 seconds · Home Assistant light turned ON"
                                        trace("No optical data for 10 seconds · Home Assistant light turned ON")
                                    } catch (e: CancellationException) {
                                        throw e
                                    } catch (e: Exception) {
                                        val error = e.localizedMessage ?: e.javaClass.simpleName
                                        optical.text = "No optical data for 10 seconds · Home Assistant failed: $error"
                                        trace("Home Assistant light-on failed: $error")
                                    }
                                }
                            } else if (elapsed > 2000) {
                                if (!noDataLogged && !lightsOffLogged) {
                                    noDataLogged = true
                                    val msg = "No data received on the optical sensor."
                                    optical.text = msg
                                    trace(msg)
                                }
                            }
                        }
                    }

                    val readings = launch(start = CoroutineStart.UNDISPATCHED) {
                        SensorBioSDK.ppg.collect { sample ->
                            count++
                            lastSampleTime = android.os.SystemClock.elapsedRealtime()
                            noDataLogged = false
                            lightsOffLogged = false
                            val now = lastSampleTime
                            if (now - refreshed >= 100) {
                                refreshed = now
                                optical.text = "Band optical signal · ${sample.wavelength}\nValue ${sample.value} · ${sample.epochMsec} ms\n$count samples received"
                            }
                        }
                    }
                    try {
                        SensorBioSDK.recordDetailedBiometrics(60, 30)
                        optical.text = "Spot check complete · $count optical samples received"
                        trace("Spot check complete · $count optical samples received")
                    } catch (e: CancellationException) {
                        optical.text = "Spot check stopped."
                        trace("Spot check stopped.")
                        throw e
                    } catch (e: Exception) {
                        optical.text = "Spot check: ${e.localizedMessage ?: e.javaClass.simpleName} · $count samples"
                        trace("Spot check error: ${e.localizedMessage ?: e.javaClass.simpleName}")
                    } finally {
                        watchdog.cancel()
                        readings.cancel()
                    }
                }
            }
        } }
        button("Cancel optical recording") { spotCheck?.cancel() }
        button("Check wristband status") { withBluetooth {
            lifecycleScope.launch {
                val connected = SensorBioSDK.connected.value
                val ready = SensorBioSDK.isFullyConfigured.value
                val last = SensorBioSDK.lastSyncd.value?.let { Date(it).toString() } ?: "none"
                val org = SensorBioSDK.organization.value?.let { "${it.orgName} (${it.orgId})" } ?: "unknown"
                val batt = SensorBioSDK.batteryLevel.value?.let { "$it%" } ?: "?"
                val worn = SensorBioSDK.worn.value?.toString() ?: "?"
                offlineModeState = probeOfflineMode()
                status.text = "Band connected: $connected · Ready: $ready · Battery: $batt · Worn: $worn\n" +
                    "Raw logging: ${SensorBioSDK.rawDataEnabled} · Last sync: $last\n" +
                    "Org: $org\nOffline mode: $offlineModeState"
                trace("Status: conn=$connected ready=$ready raw=${SensorBioSDK.rawDataEnabled} offlineMode=$offlineModeState")
            }
        } }
        button("Sync and analyze band data") { withBluetooth {
            if (!signedIn) status.text = "Sign in first."
            else runAction {
                status.text = "Syncing wristband…"
                collectSyncedPages = true
                trace("Sync & analyze: checking offline mode & calling syncDeviceData(force=true)…")
                offlineModeState = probeOfflineMode()
                val triggered = SensorBioSDK.syncDeviceData(force = true)
                trace("Sync & analyze: syncDeviceData(force=true) returned $triggered (BLE syncing=${SensorBioSDK.deviceSyncing.value})")
                collectPages(source = "Sync & analyze")
            }
        } }
        button("Live monitor · auto-sync every ${SYNC_INTERVAL_MS / 1000} s") { withBluetooth {
            when {
                !signedIn -> status.text = "Sign in first."
                autoSync?.isActive == true -> Unit
                else -> {
                    collectSyncedPages = true
                    monitorCycle = 0
                    status.text = "Live monitoring: auto-syncing band every ${SYNC_INTERVAL_MS / 1000} s (batch BLE sync, no live IMU stream in SDK). Keep screen open."
                    trace("Live monitor STARTED (every ${SYNC_INTERVAL_MS / 1000}s). Note: SensorBioSDK 7.0.0 has no live IMU stream; each tick runs syncDeviceData(force=true) -> syncCompleted -> getDevicePackets().")
                    autoSync = lifecycleScope.launch {
                        offlineModeState = probeOfflineMode()
                        trace("Live monitor offline-mode check: $offlineModeState")
                        while (isActive) {
                            monitorCycle++
                            trace("Live monitor cycle #$monitorCycle: calling syncDeviceData(force=true)…")
                            try {
                                val started = SensorBioSDK.syncDeviceData(force = true)
                                trace("Live monitor cycle #$monitorCycle: syncDeviceData returned $started (syncing=${SensorBioSDK.deviceSyncing.value}, pct=${SensorBioSDK.percentSynced.value}%)")
                            }
                            catch (e: CancellationException) { throw e }
                            catch (e: Exception) {
                                val msg = "Sync failed: ${e.localizedMessage ?: e.javaClass.simpleName}"
                                status.text = msg
                                trace("Live monitor cycle #$monitorCycle error: $msg")
                            }
                            delay(SYNC_INTERVAL_MS)
                        }
                    }
                    refreshLiveSummary()
                }
            }
        } }
        button("Stop monitoring syncs") {
            autoSync?.cancel()
            autoSync = null
            collectSyncedPages = false
            status.text = "Monitoring stopped"
            trace("Live monitor STOPPED after $monitorCycle cycle(s).")
        }
        panel.addView(TextView(this).apply {
            text = "What Sync / Live Monitor Is Doing"
            textSize = 18f
            setPadding(0, 24, 0, 8)
        })
        liveSummary = TextView(this).apply {
            textSize = 13f
            typeface = Typeface.MONOSPACE
            setPadding(16, 12, 16, 12)
        }.also { panel.addView(it) }
        button("Clear activity log") {
            traceLines.clear()
            activityLog.text = "(activity log cleared)"
        }
        activityLog = TextView(this).apply {
            textSize = 12f
            typeface = Typeface.MONOSPACE
            text = "(Tap 'Check wristband status', 'Sync and analyze band data', or 'Live monitor' to see step-by-step SDK activity here)"
            setPadding(16, 12, 16, 12)
        }.also { panel.addView(it) }
        refreshLiveSummary()

        var lastUploadLogMs = 0L
        SensorBioSDK.logHandler = { level, msg, args ->
            val formatted = if (msg == null) "" else if (args.isEmpty()) msg else try {
                String.format(Locale.US, msg, *args)
            } catch (_: Exception) {
                "$msg ${args.joinToString()}"
            }
            Log.println(
                when (level) {
                    SB_LogLevel.V -> Log.VERBOSE
                    SB_LogLevel.D -> Log.DEBUG
                    SB_LogLevel.I -> Log.INFO
                    SB_LogLevel.W -> Log.WARN
                    SB_LogLevel.E -> Log.ERROR
                },
                "SensorBioSDK",
                formatted
            )
            val isUploadRpc = formatted.contains("UploadDeviceDataPackets", ignoreCase = true)
            if (isUploadRpc) {
                val now = android.os.SystemClock.elapsedRealtime()
                if (now - lastUploadLogMs >= 5000L) {
                    lastUploadLogMs = now
                    trace("SDK[${level.name}]: Uploading raw packets to Sensor Bio cloud (UploadDeviceDataPackets) because offline mode is OFF")
                }
            } else if (level != SB_LogLevel.V && (
                formatted.contains("sync", ignoreCase = true) ||
                formatted.contains("packet", ignoreCase = true) ||
                formatted.contains("offline", ignoreCase = true) ||
                formatted.contains("raw", ignoreCase = true) ||
                formatted.contains("imu", ignoreCase = true) ||
                level == SB_LogLevel.W ||
                level == SB_LogLevel.E
            )) {
                trace("SDK[${level.name}]: ${formatted.take(180)}")
            }
        }

        lifecycleScope.launch {
            SensorBioSDK.deviceSyncing.collect { syncing ->
                refreshLiveSummary()
                if (syncing) trace("BLE state: deviceSyncing=true (${SensorBioSDK.percentSynced.value}%)")
            }
        }
        lifecycleScope.launch {
            SensorBioSDK.percentSynced.collect { pct ->
                refreshLiveSummary()
                if (SensorBioSDK.deviceSyncing.value && pct > 0) {
                    trace("BLE sync progress: $pct%")
                }
            }
        }
        lifecycleScope.launch {
            SensorBioSDK.analyticsEvents.collect { event ->
                if (event.name.contains("sync", ignoreCase = true) ||
                    event.name.contains("packet", ignoreCase = true) ||
                    event.name.contains("device", ignoreCase = true)
                ) {
                    trace("SDK event '${event.name}': ${event.properties}")
                }
            }
        }
        lifecycleScope.launch {
            SensorBioSDK.syncCompleted.collect { result ->
                lastSyncSummary = if (result == null) "null"
                else "ack=${result.acknowledge}, logCount=${result.logCount}, dur=${String.format(Locale.US, "%.2f", result.syncDuration)}s"
                trace("syncCompleted fired: $lastSyncSummary")
                if (!collectSyncedPages) return@collect
                try { collectPages(source = "syncCompleted") }
                catch (e: CancellationException) { throw e }
                catch (e: Exception) {
                    val msg = e.localizedMessage ?: "Sync delivery failed"
                    status.text = msg
                    trace("syncCompleted -> collectPages error: $msg")
                }
            }
        }
        lifecycleScope.launch {
            SensorBioSDK.pairingState.collect { state ->
                devices.removeAllViews()
                pairStatus.text = when (state) {
                    is SB_PairingState.Scanning -> {
                        for (device in state.devices) button(device.name ?: device.macAddress, devices) {
                            withBluetooth { SensorBioSDK.selectDevice(device.macAddress) }
                        }
                        "Scanning for bands…"
                    }
                    is SB_PairingState.Connecting -> "Connecting…"
                    is SB_PairingState.AwaitingConfirmation -> "Press the button on the blinking band."
                    is SB_PairingState.Paired -> "Paired"
                    is SB_PairingState.Failed -> "Pairing failed: ${state.reason}"
                    null -> ""
                }
                if (state != null) button(if (state is SB_PairingState.Scanning) "Cancel" else "Dismiss", devices) {
                    SensorBioSDK.endPairing()
                }
            }
        }
        lifecycleScope.launch {
            SensorBioSDK.reauthenticationRequired.collect {
                signedIn = false
                collectSyncedPages = false
                autoSync?.cancel()
                autoSync = null
                status.text = "Session expired. Sign in again."
                trace("Session expired (reauthenticationRequired).")
            }
        }
    }

    private companion object {
        const val SYNC_INTERVAL_MS = 5000L
        const val LIGHT_ENTITY = "light.living_room_living_room_2"
        const val PHONE_FLIP_COOLDOWN_MS = 3000L
        const val SENSORBIO_TOKEN_URL = "https://api.sensorbio.com/sdk/v1/token"
        const val SDK_KEY_OPTION = 1
        const val PREF_USER_ID = "sensorbio_user_id"
        const val PREF_HOME_ASSISTANT_URL = "home_assistant_url"
    }

    private val deliveryLock = Mutex()
    private suspend fun collectPages(source: String): Unit = deliveryLock.withLock {
        trace("$source -> processing SensorBioSDK.getDevicePackets() locally…")
        var samples = 0
        var gestures = 0
        var info = ""
        var pageIndex = 0
        val pages = SensorBioSDK.getDevicePackets { page ->
            pageIndex++
            val streamNames = page.csv.keys.joinToString(",") { it.streamName }
            trace("$source -> page #$pageIndex serial=${page.serialNumber} end=${page.isEndOfStream} streams=[$streamNames]")
            val imuStreams = mutableMapOf<String, ImuStream>()
            for ((stream, rows) in page.csv) {
                imuStreams[stream.streamName] = ImuStream(stream.csvHeader, rows)
            }
            val result = gestureProcessor.processPage(page.serialNumber, page.isEndOfStream, imuStreams)
            samples += result.samples
            gestures += result.events.size
            noteEvents(result.events)
            info = result.info
            trace("$source -> local page #$pageIndex: ${result.samples} imu samples, ${result.events.size} gesture(s) ($info)")
        }
        val note = when {
            pages == 0 -> if (offlineModeState.startsWith("OFF")) {
                "Offline mode is OFF on your Sensor Bio org, so the SDK uploads synced packets to Sensor Bio cloud instead of storing them for getDevicePackets()."
            } else {
                "No stored pages available (check organization offline mode or wait for new samples)."
            }
            samples == 0 -> "Pages received without accelerometer rows. Check raw capture configuration."
            else -> ""
        }
        lastPacketsSummary = "$pages page(s), $samples wrist samples, $gestures gesture(s)"
        trace("$source -> local getDevicePackets() finished: $lastPacketsSummary")
        if (note.isNotEmpty()) trace("Why 0 samples: $note")
        status.text = "$source: $lastPacketsSummary.\n$note" +
            if (info.isNotEmpty()) "\nLast page · $info" else ""
        refreshLiveSummary()
    }

    override fun onStop() {
        phoneMotion.stop()
        super.onStop()
    }

    override fun onStart() {
        super.onStart()
        lifecycleScope.launch {
            try {
                signedIn = SensorBioSDK.hydrateSession() is SB_HydrateSessionResult.SignedIn
                if (signedIn && offlineModeState.startsWith("unknown")) {
                    offlineModeState = probeOfflineMode()
                    refreshLiveSummary()
                }
            }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) { signedIn = false }
        }
    }
}
