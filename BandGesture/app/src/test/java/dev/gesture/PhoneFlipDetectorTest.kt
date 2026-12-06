package dev.gesture

import org.junit.Assert.assertEquals
import org.junit.Test

class PhoneFlipDetectorTest {
    @Test
    fun initialFaceDoesNotTriggerAndStableFlipTriggersOncePerChange() {
        var actions = 0
        val detector = PhoneFlipDetector { actions++ }

        detector.sample(0, 9.8f)
        detector.sample(350, 9.8f)
        assertEquals(0, actions)

        detector.sample(400, -9.8f)
        detector.sample(749, -9.8f)
        assertEquals(0, actions)
        detector.sample(750, -9.8f)
        detector.sample(800, -9.8f)
        assertEquals(1, actions)

        detector.sample(900, 9.8f)
        detector.sample(1250, 9.8f)
        assertEquals(2, actions)
        assertEquals(2, detector.flipCount)
    }

    @Test
    fun unstableOrientationDoesNotCompleteFlipTimer() {
        var actions = 0
        val detector = PhoneFlipDetector { actions++ }

        detector.sample(0, 9.8f)
        detector.sample(350, 9.8f)
        detector.sample(400, -9.8f)
        detector.sample(600, 0f)
        detector.sample(700, -9.8f)
        detector.sample(1049, -9.8f)
        assertEquals(0, actions)
        detector.sample(1050, -9.8f)
        assertEquals(1, actions)
    }
}
