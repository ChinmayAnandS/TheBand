package dev.gesture

import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import java.util.Locale

class PhoneMotion(
    private val manager: SensorManager,
    private val display: (String) -> Unit,
    private val onFlip: () -> Unit,
) : SensorEventListener {
    private var detector = Tilt()
    private val flipDetector = PhoneFlipDetector(onFlip)
    private var lastDisplay = -1L
    private var running = false

    fun start() {
        stop()
        detector = Tilt()
        flipDetector.reset()
        lastDisplay = -1
        val sensor = manager.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        running = sensor != null && manager.registerListener(this, sensor, SensorManager.SENSOR_DELAY_GAME)
        display(if (running) "Phone sensor · Lay face-up, then flip the phone over." else "Phone accelerometer unavailable.")
    }

    fun stop() {
        if (running) {
            manager.unregisterListener(this)
            running = false
            display("Phone sensor stopped.")
        }
    }

    override fun onSensorChanged(event: SensorEvent) {
        if (!running) return
        val t = event.timestamp / 1000000
        val (x, y, z) = event.values
        detector.sample(t, x.toDouble(), y.toDouble(), z.toDouble())
        flipDetector.sample(t, z)

        if (lastDisplay >= 0 && t - lastDisplay < 100) return
        lastDisplay = t
        val tilt = if (detector.angle.isFinite()) "%.0f°".format(detector.angle) else "hold still"
        val faceLabel = flipDetector.faceLabel
        display(String.format(
            Locale.US,
            "Phone accelerometer (m/s²)\nX %.2f   Y %.2f   Z %.2f\nFace: %s · Flips: %d\nTilt: %s · Tilt gestures: %d",
            x, y, z, faceLabel, flipDetector.flipCount, tilt, detector.count
        ))
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
}
