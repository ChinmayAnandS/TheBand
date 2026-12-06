package dev.gesture

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PhoneFlipActionGateTest {
    @Test
    fun blocksConcurrentAndCooldownFlipActions() {
        val gate = PhoneFlipActionGate(cooldownMs = 3_000)

        assertTrue(gate.tryStart(1_000))
        assertFalse(gate.tryStart(1_100))
        gate.finish(2_000)

        assertFalse(gate.tryStart(4_999))
        assertTrue(gate.tryStart(5_000))
    }
}
