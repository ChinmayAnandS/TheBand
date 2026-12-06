package dev.gesture

import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import java.util.Locale

class PhoneMotion(private val manager: SensorManager, private val display: (String) -> Unit) : SensorEventListener {
    private var detector = Tilt()
    private var lastDisplay = -1L
    private var running = false

    fun start() {
        stop()
        detector = Tilt()
        lastDisplay = -1
        val sensor = manager.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        running = sensor != null && manager.registerListener(this, sensor, SensorManager.SENSOR_DELAY_GAME)
        display(if (running) "Phone sensor · Hold still for one second." else "Phone accelerometer unavailable.")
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
        if (lastDisplay >= 0 && t - lastDisplay < 100) return
        lastDisplay = t
        val tilt = if (detector.angle.isFinite()) "%.0f°".format(detector.angle) else "hold still"
        display(String.format(Locale.US, "Phone accelerometer (m/s²)\nX %.2f   Y %.2f   Z %.2f\nTilt: %s    Gestures: %d",
            x, y, z, tilt, detector.count))
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
}
