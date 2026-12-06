package dev.gesture

internal class PhoneFlipDetector(private val onFlip: () -> Unit) {
    private enum class Face { UP, DOWN }

    private var stableFace: Face? = null
    private var candidateFace: Face? = null
    private var candidateSince = 0L
    var flipCount = 0
        private set

    val faceLabel: String
        get() = stableFace?.name?.lowercase() ?: "settling"

    fun reset() {
        stableFace = null
        candidateFace = null
        candidateSince = 0L
        flipCount = 0
    }

    fun sample(timeMs: Long, z: Float) {
        val observedFace = when {
            z in FACE_UP_RANGE -> Face.UP
            z in FACE_DOWN_RANGE -> Face.DOWN
            else -> null
        }

        if (observedFace == null) {
            candidateFace = null
            return
        }
        if (observedFace != candidateFace) {
            candidateFace = observedFace
            candidateSince = timeMs
            return
        }
        if (timeMs - candidateSince < FACE_STABLE_MS || observedFace == stableFace) return

        val wasAlreadyStable = stableFace != null
        stableFace = observedFace
        if (wasAlreadyStable) {
            flipCount++
            onFlip()
        }
    }

    private companion object {
        val FACE_UP_RANGE = 8f..10.5f
        val FACE_DOWN_RANGE = -10.5f..-8f
        const val FACE_STABLE_MS = 350L
    }
}
