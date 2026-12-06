package dev.gesture

import java.net.InetAddress
import java.net.URI
import java.util.Locale

internal object HomeAssistantEndpoint {
    fun normalize(value: String): String {
        val input = value.trim().trimEnd('/')
        require(input.isNotBlank()) {
            "Enter the Home Assistant URL, such as http://192.168.1.50:8123."
        }
        val uri = try {
            URI(input)
        } catch (e: Exception) {
            throw IllegalArgumentException("Enter a valid Home Assistant URL.", e)
        }
        val scheme = uri.scheme?.lowercase(Locale.ROOT)
        require(scheme == "http" || scheme == "https") {
            "The Home Assistant URL must start with http:// or https://."
        }
        val host = uri.host
        require(!host.isNullOrBlank() && uri.rawUserInfo == null &&
            uri.rawQuery == null && uri.rawFragment == null &&
            (uri.rawPath.isNullOrEmpty() || uri.rawPath == "/")
        ) {
            "Enter only the Home Assistant host and optional port, without a path or credentials."
        }
        require(scheme == "https" || isLocalHost(host)) {
            "For HTTP, use a local VM IP address or a .local hostname. Use HTTPS for remote hosts."
        }
        return input
    }

    private fun isLocalHost(host: String): Boolean {
        if (host.equals("localhost", ignoreCase = true) ||
            host.endsWith(".local", ignoreCase = true)
        ) {
            return true
        }

        val octets = host.split('.')
        if (octets.size == 4 && octets.all { it.isNotEmpty() && it.all(Char::isDigit) }) {
            val address = octets.map { it.toIntOrNull() ?: return false }
            if (address.any { it !in 0..255 }) return false
            return address[0] == 10 ||
                address[0] == 127 ||
                (address[0] == 172 && address[1] in 16..31) ||
                (address[0] == 192 && address[1] == 168) ||
                (address[0] == 169 && address[1] == 254)
        }

        if (host.contains(':')) {
            val address = runCatching { InetAddress.getByName(host.trim('[', ']')) }.getOrNull()
            return address != null &&
                (address.isLoopbackAddress || address.isSiteLocalAddress || address.isLinkLocalAddress)
        }
        return false
    }
}
