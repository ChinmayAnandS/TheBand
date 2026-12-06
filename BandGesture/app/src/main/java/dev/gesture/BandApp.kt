package dev.gesture

import android.app.Application
import com.sensorbio.sensorbiosdk.SensorBioSDK

class BandApp : Application() {
    override fun onCreate() {
        super.onCreate()
        SensorBioSDK.initialize(this)
    }
}
