package dev.gesture

internal class PhoneFlipActionGate(private val cooldownMs: Long) {
    private var requestInProgress = false
    private var lastFinishedAtMs: Long? = null

    fun tryStart(nowMs: Long): Boolean {
        if (requestInProgress) return false
        val lastFinished = lastFinishedAtMs
        if (lastFinished != null && nowMs - lastFinished < cooldownMs) return false
        requestInProgress = true
        return true
    }

    fun finish(nowMs: Long) {
        if (!requestInProgress) return
        requestInProgress = false
        lastFinishedAtMs = nowMs
    }
}
