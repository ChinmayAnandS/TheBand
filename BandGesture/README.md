# Band Gesture for Android

Single-wearer Android app using Sensor Bio Android SDK 7.0.0. The app pairs a physical band, syncs its stored samples, and detects wrist gestures locally on the phone. The normal Android workflow does not require the Python bridge or a laptop.

**Read this first: this is sync-based, not instantaneous.** The SDK does not expose a live accelerometer stream. Raw accelerometer data reaches the app in batches after the band syncs, and only when your Sensor Bio organization has *offline mode* and *raw sensor capture* enabled (ask developers@sensorbio.com). Live monitoring asks the band to sync every 5 s, so expect a few seconds between a movement and its action. The newest second or two of data waits for the next sync. If the band does not tolerate frequent syncs, raise `SYNC_INTERVAL_MS` in MainActivity.kt. This has not been tested against a real band yet; the first thing to do with one is the "Check your data" steps below.

Gestures detected (accelerometer only):

| Gesture | What you do | Notes |
| --- | --- | --- |
| `wrist_tilt_90` | Hold neutral 1 s (calibrates), tilt about 90°, hold 0.3 s | Event `direction` is the axis gravity now points along |
| `flick` | One short sharp jerk from rest | Event `direction` is the axis of the push |
| `shake` | Shake back and forth for 0.6 to 3 s from rest | No direction |

Flick and shake only count when the wrist was still for 0.5 s first, so walking and ordinary arm movement are ignored. Tilting never counts as a flick or shake, because rotating the wrist does not change the total acceleration.

## Sign in directly from the phone

In the app, select **Organization API key** or **SDK key**, enter that Sensor Bio credential, and enter a stable wearer ID. An SDK key ID is optional when using an organization API key. Tap **Sign in with Sensor Bio**; the app exchanges the credential directly with Sensor Bio over HTTPS, then clears the credential field. The wearer ID is kept on the phone so it remains stable between launches.

The key is held only in app memory for the token exchange and is not saved in preferences or source code. Prefer a scoped SDK key when available. Anyone able to inspect a running or compromised phone may still be able to access a key while it is being used; revoke it if exposed. Your organization must enable offline mode and raw accelerometer capture for local packet analysis.

## Test live on the phone

Tap **Start phone tilt and flip detection** to read the phone accelerometer. For a light gesture, leave the phone flat with its screen up until the readout says `Face: up`, then flip it screen-down and hold it steady for about 350 ms. Each stable face-up/face-down change checks the current Home Assistant state and turns the light the other way; a toast shows whether it is switching ON or OFF. Repeated flips are ignored while a request is running and for 3 seconds after it finishes. Enter a Home Assistant token in the app first. Detection runs only while enabled and the app is in the foreground. The phone readout also shows the accelerometer axes, relative tilt, and flip count.

The face-up/down Z-axis approach follows the Apache-2.0-licensed [Sensey FlipTrigger](https://github.com/nisrulz/sensey/blob/develop/sensey/src/main/kotlin/com/github/nisrulz/sensey/gesture/flip/FlipTrigger.kt); this app uses its own detector with a stability delay to reduce accidental triggers.

With the band paired and ready, Record 60 s · live band optical signal starts a real SDK biometric spot check and displays incoming optical samples from the band (value, wavelength, sample timestamp). Normal completion finalizes the spot check. Cancel optical recording aborts it. Optical amplitude cannot measure a wrist angle. Check wristband status displays the connection, configuration, raw logging flag and last completed sync.

Set the Home Assistant URL in the app to an address reachable from the phone, such as `http://192.168.1.50:8123` for a VM on your LAN. The phone and VM must be able to reach each other; a VM using host-only or isolated networking will not be reachable from the phone. For HTTP, the app accepts local IP addresses and `.local` hostnames; HTTPS can use any host. Enter a Home Assistant long-lived access token in the app; it is not stored. The local HTTP connection is not encrypted, so use HTTPS if your Home Assistant setup supports it.

During an active optical recording, if no optical samples arrive for 10 seconds, the app sends Home Assistant a `light.turn_on` request for `light.living_room_living_room_2`. This absence-of-data signal is only an assumption that the band is not being worn, and is not a reliable wear detector. Revoke any access token accidentally shared or exposed.

## Install the app

1. In Android Studio open the **BandGesture** folder containing settings.gradle.kts. Use JDK 17 or a compatible Android Studio embedded JDK. Install Android SDK Platform 36 and Android SDK Platform-Tools via SDK Manager. Let Gradle sync and download the vendor SDK.
2. On an Android 10+ phone enable Developer options and USB debugging. Plug the phone into your computer and accept the USB debugging authorization.
3. In Android Studio select the phone and run the **app** debug configuration. The synthetic tilt and flick buttons test the on-phone detector without the band or laptop. To build the debug APK from the project root use `.\gradlew.bat :app:assembleDebug`. Output is app/build/outputs/apk/debug/app-debug.apk.

## Use the wristband

Confirm offline mode and raw accelerometer capture with your Sensor Bio organization administrator. Enter a Sensor Bio API or SDK key and a stable wearer ID in the app, then tap **Sign in with Sensor Bio**. Grant Bluetooth permissions, enable Bluetooth, tap **Connect band**, select the device and press the blinking band's button. On Android 10/11 enable Location Services for Bluetooth discovery.

### Check your data first (5 minutes)

1. Tap **Check wristband status**. It should show connected, ready, and raw logging true.
2. Tap **Sync and analyze band data**. The status line reports pages, accelerometer samples, and gestures, plus a line such as `streams: imu=1500, ppg=…; 1500 imu rows, 30.0 s, ~50 Hz, units look like g`. That tells you which streams arrived, the sample rate, and the units the phone inferred. "Pages received without accelerometer rows" means raw capture is not enabled for your organization.
3. Recent recognized gestures and per-page processing details appear on the phone; no data is sent to a laptop bridge.

The phone detects units automatically (m/s², g, mg, or raw counts assuming the wrist was mostly at rest). For Python backend replay only, override the scale by setting `GESTURE_ACCEL_SCALE` to a multiplier to m/s² before starting Uvicorn, for example `9.80665` for g.

### Run it

Tap **Live monitor · auto-sync every 5 s** and keep the app open. Start with the wrist steady in neutral for at least one second, then perform a gesture. Each recognized gesture appears under "Recent gestures" on the phone with its direction. The app currently logs band gestures; it does not run the optional Python `BINDINGS` actions on the phone. Phone-flip and optical no-data Home Assistant actions are separate.

## Tune and debug with real data

Use **Test 90° tilt · synthetic samples** and **Test flick · synthetic samples** to verify local detection without the band. Automated Android detector tests run with `.\gradlew.bat :app:testDebugUnitTest`. The Python detector and bridge remain in `backend` for offline development and replay; they are not required by the Android app.

## Known limits

- Latency is sync-bound (seconds), not real time. For anything faster you need a live IMU stream from Sensor Bio.
- Tilt is relative to the pose held at calibration. Rotation about the gravity axis cannot be inferred from an accelerometer alone. Although the SDK also provides a gyroscope stream (`gyro`), the phone-local detector currently uses only accelerometer data.
- The shake and flick thresholds are tuned on synthetic motion, not on a real wrist. Expect to adjust `GESTURE_PEAK_G` after replaying real captures.
- Live monitoring runs only while the app screen is open. There is no background service.

## Analyze a raw wrist-motion export

The standalone `backend/sensorbio_wrist_motion.py` script can request an accelerometer CSV export, wait for the export job, download the emailed link, and detect sustained wrist-orientation changes. Sensor Bio documents this raw-export API as deprecated and supported only for EVO (legacy) devices; exports may be billable. It will not retrieve raw motion from newer Sensor Bio devices.

In PowerShell 7.1+, from the project root:

```powershell
cd backend
$env:SENSORBIO_API_KEY = Read-Host "Organization API key" -MaskInput
.\.venv\Scripts\python.exe .\sensorbio_wrist_motion.py run --user-id "YOUR_USER_ID" --email "you@example.com"
Remove-Item Env:\SENSORBIO_API_KEY
```

`run` polls for up to 10 minutes, then prompts for the HTTPS download link sent to the email address. It downloads the CSV or ZIP and analyzes the most recent 60 seconds of samples. If a ZIP contains multiple accelerometer CSVs, specify one with `--member`. Position labels such as `+X` and `-Z` refer to the band sensor's axes, not calibrated anatomical directions. To separately request an export or analyze a link received earlier, use the `request` or `analyze` subcommands; run `python .\sensorbio_wrist_motion.py --help` for options.

## Integration references

- [Published Maven release and SDK interface](https://github.com/GetSensr-io/mobile_sensorbio_sdk_android_binary)
- [Android device packet export and sync timing](https://developers.sensorbio.com/sdk/android/server-apis-flat-on-the-facade/)
- [SDK token exchange and credential options](https://developers.sensorbio.com/sdk/android/minting-sdk-tokens-your-backend/)
