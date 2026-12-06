package dev.gesture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.sin

class WristGestureProcessorTest {
    @Test
    fun detectsTiltFlickAndShakeLocallyFromSensorPage() {
        val processor = WristGestureProcessor()
        val result = processor.processPage("BAND1", end = true, mapOf("imu" to stream(syntheticSamples())))

        assertEquals(listOf("wrist_tilt_90", "flick", "shake"), result.events.map { it.event })
        assertEquals("+x", result.events[0].direction)
        assertEquals("+x", result.events[1].direction)
        assertTrue(result.calibrated)
        assertTrue(result.info.contains("imu rows"))
    }

    @Test
    fun parsesAxisHeaderVariantsAndSortsByTimestamp() {
        val processor = WristGestureProcessor()
        val result = processor.processPage(
            "BAND1",
            end = true,
            mapOf("imu" to ImuStream("ts(ns),AccX (m/s2),AccY (m/s2),AccZ (m/s2)", "2000000000,1,2,3\n1000000000,4,5,6\n")),
        )

        assertTrue(result.info.contains("2 imu rows"))
    }

    @Test
    fun detectsSyntheticGesturesWhenSensorReportsGravityInGs() {
        val result = WristGestureProcessor().processPage(
            "BAND1",
            end = true,
            mapOf("imu" to stream(syntheticSamples(), multiplier = 1 / GRAVITY)),
        )

        assertEquals(listOf("wrist_tilt_90", "flick", "shake"), result.events.map { it.event })
    }

    @Test
    fun detectorStateContinuesAcrossSensorPages() {
        val samples = syntheticSamples()
        val processor = WristGestureProcessor()

        val first = processor.processPage("BAND1", end = false, mapOf("imu" to stream(samples.take(80))))
        val second = processor.processPage("BAND1", end = true, mapOf("imu" to stream(samples.drop(80))))

        assertTrue(first.events.isEmpty())
        assertEquals(listOf("wrist_tilt_90", "flick", "shake"), second.events.map { it.event })
    }

    @Test
    fun duplicatePageDoesNotEmitGesturesTwice() {
        val processor = WristGestureProcessor()
        val page = mapOf("imu" to stream(syntheticSamples()))

        val first = processor.processPage("BAND1", end = true, page)
        val duplicate = processor.processPage("BAND1", end = true, page)

        assertEquals(3, first.events.size)
        assertTrue(duplicate.duplicate)
        assertTrue(duplicate.events.isEmpty())
    }

    private data class Sample(val timeMs: Long, val x: Double, val y: Double, val z: Double)

    private fun stream(samples: List<Sample>, multiplier: Double = 1.0): ImuStream {
        val rows = samples.joinToString(separator = "", postfix = "") {
            "${it.timeMs * 1_000_000},${it.x * multiplier},${it.y * multiplier},${it.z * multiplier}\n"
        }
        return ImuStream("ts(ns),x,y,z", rows)
    }

    private fun syntheticSamples(): List<Sample> {
        val samples = mutableListOf<Sample>()
        var timeMs = 0L

        fun hold(durationMs: Int, x: Double, y: Double, z: Double) {
            repeat(durationMs / STEP_MS) {
                samples += Sample(timeMs, x, y, z)
                timeMs += STEP_MS
            }
        }

        hold(1300, 0.0, 0.0, GRAVITY)
        hold(1100, GRAVITY, 0.0, 0.0)
        hold(1100, 0.0, 0.0, GRAVITY)
        hold(60, 1.5 * GRAVITY, 0.0, GRAVITY)
        hold(60, -GRAVITY, 0.0, GRAVITY)
        hold(1100, 0.0, 0.0, GRAVITY)
        repeat(50) { index ->
            samples += Sample(timeMs, 0.0, 0.0, GRAVITY + GRAVITY * sin(2 * PI * 5 * index * STEP_MS / 1000))
            timeMs += STEP_MS
        }
        hold(1000, 0.0, 0.0, GRAVITY)
        return samples
    }

    private companion object {
        const val GRAVITY = 9.80665
        const val STEP_MS = 20
    }
}
