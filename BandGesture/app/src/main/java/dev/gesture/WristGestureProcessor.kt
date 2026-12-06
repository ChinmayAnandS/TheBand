package dev.gesture

import java.security.MessageDigest
import java.util.LinkedHashMap
import java.util.Locale
import kotlin.math.abs
import kotlin.math.acos
import kotlin.math.hypot
import kotlin.math.max

internal data class ImuStream(val header: String, val rows: String)

internal data class BandGestureEvent(
    val event: String,
    val timestampMs: Long,
    val direction: String? = null,
    val angleDegrees: Double? = null,
    val peakG: Double? = null,
    val durationMs: Long? = null,
)

internal data class GesturePageResult(
    val samples: Int,
    val events: List<BandGestureEvent>,
    val calibrated: Boolean,
    val info: String,
    val duplicate: Boolean = false,
)

internal class WristGestureProcessor {
    private data class Sample(val timestampMs: Long, val axes: Vector3)
    private data class UnitScale(val multiplier: Double, val label: String)

    private val detectors = mutableMapOf<String, BandDetector>()
    private val processedPages = LinkedHashMap<String, GesturePageResult>()

    @Synchronized
    fun processPage(serial: String, end: Boolean, streams: Map<String, ImuStream>): GesturePageResult {
        require(serial.isNotBlank()) { "Band page serial is required." }
        val digest = pageDigest(serial, end, streams)
        processedPages[digest]?.let {
            return it.copy(samples = 0, events = emptyList(), info = "duplicate page ignored", duplicate = true)
        }

        val rawSamples = streams["imu"]?.let(::parseImu).orEmpty()
        val detector = detectors.getOrPut(serial) { BandDetector() }
        val samples = if (rawSamples.isEmpty()) {
            emptyList()
        } else {
            val scale = detector.scale?.let { UnitScale(it, detector.unit ?: "configured") }
                ?: chooseScale(rawSamples)
            if (detector.scale == null && rawSamples.size >= MIN_SAMPLES_TO_REMEMBER_SCALE) {
                detector.scale = scale.multiplier
                detector.unit = scale.label
            }
            rawSamples.map { Sample(it.timestampMs, it.axes * scale.multiplier) }
        }

        val events = mutableListOf<BandGestureEvent>()
        samples.forEach { events += detector.feed(it.timestampMs, it.axes) }
        if (end) {
            events += detector.flush()
            detectors.remove(serial)
        }

        val streamSummary = streams.entries
            .sortedBy { it.key }
            .joinToString(", ") { (name, stream) -> "$name=${stream.rows.lineSequence().count { it.isNotBlank() }}" }
            .ifEmpty { "no streams" }
        val info = "streams: $streamSummary; ${describeImu(rawSamples)}"
        val result = GesturePageResult(samples.size, events, detector.calibrated, info)
        processedPages[digest] = result
        if (processedPages.size > MAX_CACHED_PAGES) {
            processedPages.remove(processedPages.keys.first())
        }
        return result
    }

    private fun pageDigest(serial: String, end: Boolean, streams: Map<String, ImuStream>): String {
        val content = buildString {
            append(serial).append('\u0000').append(end).append('\u0000')
            streams.toSortedMap().forEach { (name, stream) ->
                append(name).append('\u0000').append(stream.header).append('\u0000')
                append(stream.rows).append('\u0000')
            }
        }
        return MessageDigest.getInstance("SHA-256")
            .digest(content.toByteArray(Charsets.UTF_8))
            .joinToString("") { (it.toInt() and 0xff).toString(16).padStart(2, '0') }
    }

    private fun parseImu(stream: ImuStream): List<Sample> {
        val header = parseCsvLine(stream.header)
        require(header.firstOrNull()?.trim()?.lowercase(Locale.ROOT) == "ts(ns)") {
            "Expected ts(ns) first, received $header"
        }
        val labels = header.map { value ->
            value.trim().lowercase(Locale.ROOT)
                .substringBefore('(')
                .substringBefore('[')
                .filter { it in 'a'..'z' }
        }
        val positions = "xyz".map { axis ->
            val matches = labels.indices.filter { index ->
                index > 0 && AXIS_COLUMN.matchEntire(labels[index])?.groupValues?.get(1) == axis.toString()
            }
            require(matches.size == 1) { "Cannot identify the $axis accelerometer column in $header" }
            matches.single()
        }
        val result = mutableListOf<Sample>()
        for (line in stream.rows.lineSequence()) {
            if (line.isBlank()) continue
            val row = parseCsvLine(line)
            require(row.size > positions.max()) { "IMU row has fewer columns than its header." }
            val values = positions.map { row[it].trim().toDouble() }
            if (values.all { it.isFinite() }) {
                val timestampNs = row.first().trim().toLong()
                result += Sample(timestampNs / NS_PER_MS, Vector3(values[0], values[1], values[2]))
            }
        }
        return result.sortedBy { it.timestampMs }
    }

    private fun parseCsvLine(line: String): List<String> {
        val fields = mutableListOf<String>()
        val field = StringBuilder()
        var quoted = false
        var index = 0
        while (index < line.length) {
            when (val char = line[index]) {
                '"' -> {
                    if (quoted && index + 1 < line.length && line[index + 1] == '"') {
                        field.append('"')
                        index++
                    } else {
                        quoted = !quoted
                    }
                }
                ',' -> if (quoted) field.append(char) else {
                    fields += field.toString()
                    field.setLength(0)
                }
                else -> field.append(char)
            }
            index++
        }
        require(!quoted) { "Unterminated quoted CSV field." }
        fields += field.toString()
        return fields
    }

    private fun chooseScale(samples: List<Sample>): UnitScale {
        val magnitudes = samples.map { it.axes.magnitude() }.sorted()
        val middle = magnitudes.size / 2
        val median = if (magnitudes.size % 2 == 0) {
            (magnitudes[middle - 1] + magnitudes[middle]) / 2
        } else {
            magnitudes[middle]
        }
        require(median > 0 && median.isFinite()) { "Accelerometer magnitude is zero; cannot infer units." }
        KNOWN_UNITS.firstOrNull { abs(median * it.multiplier - GRAVITY) <= 0.15 * GRAVITY }?.let {
            return it
        }
        return UnitScale(GRAVITY / median, "raw counts (~${median.toInt()} per g)")
    }

    private fun describeImu(samples: List<Sample>): String {
        if (samples.isEmpty()) return "no imu rows"
        val spanSeconds = (samples.last().timestampMs - samples.first().timestampMs) / 1000.0
        val rate = if (spanSeconds > 0) {
            "~${((samples.size - 1) / spanSeconds).toInt()} Hz"
        } else {
            "rate unknown"
        }
        val unit = runCatching { chooseScale(samples).label }.getOrElse { it.message ?: "unknown units" }
        return "${samples.size} imu rows, ${String.format(Locale.US, "%.1f", spanSeconds)} s, $rate, units look like $unit"
    }

    private companion object {
        const val GRAVITY = 9.80665
        const val NS_PER_MS = 1_000_000L
        const val MIN_SAMPLES_TO_REMEMBER_SCALE = 10
        const val MAX_CACHED_PAGES = 512
        val KNOWN_UNITS = listOf(
            UnitScale(1.0, "m/s²"),
            UnitScale(GRAVITY, "g"),
            UnitScale(GRAVITY / 1000, "mg"),
        )
        val AXIS_COLUMN = Regex("^(?:imu)?(?:acc(?:el(?:erometer)?)?|a)?([xyz])$")
    }
}

private data class Vector3(val x: Double, val y: Double, val z: Double) {
    operator fun plus(other: Vector3) = Vector3(x + other.x, y + other.y, z + other.z)
    operator fun minus(other: Vector3) = Vector3(x - other.x, y - other.y, z - other.z)
    operator fun times(scalar: Double) = Vector3(x * scalar, y * scalar, z * scalar)
    operator fun div(scalar: Double) = Vector3(x / scalar, y / scalar, z / scalar)

    fun magnitude(): Double = hypot(hypot(x, y), z)

    fun dominantDirection(): String {
        val axes = doubleArrayOf(x, y, z)
        val dominantIndex = axes.indices.maxBy { abs(axes[it]) }
        return (if (axes[dominantIndex] >= 0) "+" else "-") + "xyz"[dominantIndex]
    }

    companion object {
        val ZERO = Vector3(0.0, 0.0, 0.0)
    }
}

private class BandDetector {
    private data class Burst(
        val start: Long,
        var last: Long,
        var lobes: Int = 0,
        var peak: Double = 0.0,
        var firstPeak: Double = 0.0,
        var vector: Vector3? = null,
    )

    var scale: Double? = null
    var unit: String? = null
    val calibrated: Boolean
        get() = reference != null

    private var lastSample = -1L
    private var reference: Vector3? = null
    private var armed = true
    private var holdStart: Long? = null
    private var anchor: Vector3? = null
    private var holdCount = 0
    private var total = Vector3.ZERO
    private var rest: Vector3? = null
    private var calmSince: Long? = null
    private var spellOkay = false
    private var burst: Burst? = null
    private var inLobe = false

    fun feed(timestampMs: Long, axes: Vector3): List<BandGestureEvent> {
        if (timestampMs <= lastSample) return emptyList()
        val events = mutableListOf<BandGestureEvent>()
        if (burst != null && timestampMs - burst!!.last >= SETTLE_MS) {
            finishBurst()?.let(events::add)
        }
        if (timestampMs - lastSample > MAX_SAMPLE_GAP_MS) {
            clearHold()
            calmSince = null
            spellOkay = false
            burst = null
            inLobe = false
        }
        lastSample = timestampMs
        motion(timestampMs, axes)?.let(events::add)
        pose(timestampMs, axes)?.let(events::add)
        return events
    }

    fun flush(): List<BandGestureEvent> = listOfNotNull(finishBurst())

    private fun motion(timestampMs: Long, axes: Vector3): BandGestureEvent? {
        val deviation = abs(axes.magnitude() - GRAVITY) / GRAVITY
        if (deviation < GRAVITY_TOLERANCE) {
            rest = axes
            if (calmSince == null) calmSince = timestampMs
            inLobe = false
            return null
        }
        calmSince?.let { calm ->
            if (burst == null) spellOkay = timestampMs - calm >= QUIET_MS
            calmSince = null
        }
        if (!spellOkay) return null

        val currentBurst = burst ?: Burst(timestampMs, timestampMs).also { burst = it }
        currentBurst.last = timestampMs
        if (deviation >= PEAK_G) {
            if (!inLobe) {
                inLobe = true
                currentBurst.lobes++
            }
            currentBurst.peak = max(currentBurst.peak, deviation)
            if (currentBurst.lobes == 1 && deviation > currentBurst.firstPeak) {
                currentBurst.firstPeak = deviation
                currentBurst.vector = axes - (rest ?: axes)
            }
        } else if (deviation < PEAK_G / 2) {
            inLobe = false
        }
        return null
    }

    private fun finishBurst(): BandGestureEvent? {
        val completed = burst
        burst = null
        spellOkay = false
        inLobe = false
        if (completed == null || completed.peak < PEAK_G) return null

        val duration = completed.last - completed.start
        val name = when {
            duration <= FLICK_MAX_MS && completed.lobes <= 3 -> "flick"
            duration in SHAKE_MIN_MS..SHAKE_MAX_MS && completed.lobes >= 4 -> "shake"
            else -> return null
        }
        return BandGestureEvent(
            event = name,
            timestampMs = completed.start,
            direction = if (name == "flick") completed.vector?.dominantDirection() else null,
            peakG = completed.peak,
            durationMs = duration,
        )
    }

    private fun pose(timestampMs: Long, axes: Vector3): BandGestureEvent? {
        if (abs(axes.magnitude() - GRAVITY) > GRAVITY_TOLERANCE * GRAVITY) {
            clearHold()
            return null
        }
        if (anchor == null || angle(axes, anchor!!) > 5) {
            clearHold()
            anchor = axes
            holdStart = timestampMs
        }
        holdCount++
        total += axes
        val heldFor = timestampMs - (holdStart ?: timestampMs)
        val neutral = reference
        if (neutral == null) {
            if (heldFor >= CALIBRATION_MS) {
                reference = total / holdCount.toDouble()
                clearHold()
            }
            return null
        }
        if (heldFor < POSE_HOLD_MS) return null

        val degrees = angle(neutral, total)
        if (degrees <= REARM_ANGLE_DEGREES) {
            armed = true
        } else if (armed && degrees in TILT_MIN_ANGLE_DEGREES..TILT_MAX_ANGLE_DEGREES) {
            armed = false
            return BandGestureEvent(
                event = "wrist_tilt_90",
                timestampMs = timestampMs,
                direction = total.dominantDirection(),
                angleDegrees = degrees,
            )
        }
        return null
    }

    private fun clearHold() {
        holdStart = null
        anchor = null
        holdCount = 0
        total = Vector3.ZERO
    }

    private fun angle(first: Vector3, second: Vector3): Double {
        val denominator = first.magnitude() * second.magnitude()
        if (denominator == 0.0) return Double.NaN
        val cosine = (first.x * second.x + first.y * second.y + first.z * second.z) / denominator
        return Math.toDegrees(acos(cosine.coerceIn(-1.0, 1.0)))
    }

    private companion object {
        const val GRAVITY = 9.80665
        const val GRAVITY_TOLERANCE = 0.15
        const val PEAK_G = 0.5
        const val QUIET_MS = 500L
        const val SETTLE_MS = 300L
        const val FLICK_MAX_MS = 400L
        const val SHAKE_MIN_MS = 600L
        const val SHAKE_MAX_MS = 3000L
        const val MAX_SAMPLE_GAP_MS = 200L
        const val CALIBRATION_MS = 1000L
        const val POSE_HOLD_MS = 300L
        const val REARM_ANGLE_DEGREES = 20.0
        const val TILT_MIN_ANGLE_DEGREES = 80.0
        const val TILT_MAX_ANGLE_DEGREES = 100.0
    }
}
