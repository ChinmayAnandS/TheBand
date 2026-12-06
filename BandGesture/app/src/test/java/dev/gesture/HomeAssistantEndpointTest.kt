package dev.gesture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

class HomeAssistantEndpointTest {
    @Test
    fun normalizesLocalVmUrl() {
        assertEquals(
            "http://192.168.1.50:8123",
            HomeAssistantEndpoint.normalize(" http://192.168.1.50:8123/ "),
        )
    }

    @Test
    fun allowsLocalHostnameAndHttpsEndpoint() {
        assertEquals(
            "http://homeassistant.local:8123",
            HomeAssistantEndpoint.normalize("http://homeassistant.local:8123"),
        )
        assertEquals(
            "https://ha.example.com",
            HomeAssistantEndpoint.normalize("https://ha.example.com"),
        )
    }

    @Test
    fun rejectsNonLocalHttpAndUrlsWithPaths() {
        assertThrows(IllegalArgumentException::class.java) {
            HomeAssistantEndpoint.normalize("http://ha.example.com:8123")
        }
        assertThrows(IllegalArgumentException::class.java) {
            HomeAssistantEndpoint.normalize("http://192.168.1.50:8123/config")
        }
    }
}
