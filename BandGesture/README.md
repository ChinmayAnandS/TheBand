# Band Gesture for Android

Single-wearer USB development project using Sensor Bio Android SDK 7.0.0. The Android app pairs a physical band and delivers stored samples after each sync. A Python bridge on your computer detects hand movements in the accelerometer data and runs the action you bound to each one.

**Read this first: this is sync-based, not instantaneous.** The SDK does not expose a live accelerometer stream. Raw accelerometer data reaches the app in batches after the band syncs, and only when your Sensor Bio organization has *offline mode* and *raw sensor capture* enabled (ask developers@sensorbio.com). Live monitoring asks the band to sync every 5 s, so expect a few seconds between a movement and its action. The newest second or two of data waits for the next sync. If the band does not tolerate frequent syncs, raise `SYNC_INTERVAL_MS` in MainActivity.kt. This has not been tested against a real band yet; the first thing to do with one is the "Check your data" steps below.

Gestures detected (accelerometer only):

| Gesture | What you do | Notes |
| --- | --- | --- |
| `wrist_tilt_90` | Hold neutral 1 s (calibrates), tilt about 90°, hold 0.3 s | Event `direction` is the axis gravity now points along |
| `flick` | One short sharp jerk from rest | Event `direction` is the axis of the push |
| `shake` | Shake back and forth for 0.6 to 3 s from rest | No direction |

Flick and shake only count when the wrist was still for 0.5 s first, so walking and ordinary arm movement are ignored. Tilting never counts as a flick or shake, because rotating the wrist does not change the total acceleration.

## Start the bridge on Windows

Install Python 3.10+ and open PowerShell in the extracted BandGesture folder.

```powershell
cd backend
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
$env:GESTURE_TOKEN = py -c "import secrets; print(secrets.token_urlsafe(32))"
$env:GESTURE_TOKEN
.\.venv\Scripts\python -m uvicorn bridge:app --host 127.0.0.1 --port 8000
```

Copy the printed bridge token to the phone's app. For wristband sign-in, set the following variables **in the same PowerShell before starting Uvicorn**. Keep the opaque wearer identifier stable for this wearer. Supply your organization API key or use SENSORBIO_SDK_KEY for an SDK key. An organization API key requires a usable SDK key in the organization. Set SENSORBIO_SDK_KEY_ID if multiple keys qualify.

```powershell
$env:GESTURE_USER_ID = "wearer-001"
$env:SENSORBIO_API_KEY = Read-Host "Organization API key" -MaskInput
```

-MaskInput requires PowerShell 7.1+. In Windows PowerShell 5.1 set the variable through your normal environment configuration. The bridge targets Sensor Bio production.

## Test live on the phone

Tap **Start phone tilt and flip detection** to read the phone accelerometer. For a light gesture, leave the phone flat with its screen up until the readout says `Face: up`, then flip it screen-down and hold it steady for about 350 ms. Each stable face-up/face-down change checks the current Home Assistant state and turns the light the other way; a toast shows whether it is switching ON or OFF. Repeated flips are ignored while a request is running and for 3 seconds after it finishes. Enter a Home Assistant token in the app first. Detection runs only while enabled and the app is in the foreground. The phone readout also shows the accelerometer axes, relative tilt, and flip count.

The face-up/down Z-axis approach follows the Apache-2.0-licensed [Sensey FlipTrigger](https://github.com/nisrulz/sensey/blob/develop/sensey/src/main/kotlin/com/github/nisrulz/sensey/gesture/flip/FlipTrigger.kt); this app uses its own detector with a stability delay to reduce accidental triggers.

With the band paired and ready, Record 60 s · live band optical signal starts a real SDK biometric spot check and displays incoming optical samples from the band (value, wavelength, sample timestamp). Normal completion finalizes the spot check. Cancel optical recording aborts it. Optical amplitude cannot measure a wrist angle. Check wristband status displays the connection, configuration, raw logging flag and last completed sync.

During an active optical recording, if no optical samples arrive for 10 seconds, the app sends Home Assistant a `light.turn_on` request for `light.living_room_living_room_2` at `http://homeassistant.local`. Enter a Home Assistant long-lived access token in the app's token field; it is not stored in the source code. This absence-of-data signal is only an assumption that the band is not being worn, and is not a reliable wear detector. The local HTTP connection is not encrypted, so use HTTPS if your Home Assistant setup supports it. Revoke any access token accidentally shared or exposed.

## Install the app

1. In Android Studio open the **BandGesture** folder containing settings.gradle.kts. Use JDK 17 or a compatible Android Studio embedded JDK. Install Android SDK Platform 36 and Android SDK Platform-Tools via SDK Manager. Let Gradle sync and download the vendor SDK.
2. On an Android 10+ phone enable Developer options and USB debugging. Plug the phone into your computer and accept the USB debugging authorization.
3. In a second PowerShell run `adb devices`, then `adb reverse tcp:8000 tcp:8000`. If adb is outside PATH, run it by its full path, usually `"$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe"` with PowerShell's invocation operator &. Repeat the reverse command after reconnecting the phone.
4. In Android Studio select the phone and run the **app** debug configuration. Paste the bridge token and tap **Test 90° tilt · synthetic samples** or **Test flick · synthetic samples**. Expect one gesture on the phone and a matching JSON event on the computer. To build the debug APK from the project root use `.\gradlew.bat :app:assembleDebug`. Output is app/build/outputs/apk/debug/app-debug.apk.

## Use the wristband

Confirm offline mode and raw accelerometer capture with your Sensor Bio organization administrator. Tap **Sign in with Sensor Bio**, grant Bluetooth permissions, enable Bluetooth, tap **Connect band**, select the device and press the blinking band's button. On Android 10/11 enable Location Services for Bluetooth discovery.

### Check your data first (5 minutes)

1. Tap **Check wristband status**. It should show connected, ready, and raw logging true.
2. Tap **Sync and analyze band data**. The status line reports pages, accelerometer samples, and gestures, plus a line such as `streams: imu=1500, ppg=…; 1500 imu rows, 30.0 s, ~50 Hz, units look like g`. That tells you which streams arrived, the sample rate, and the units the bridge inferred. "Pages received without accelerometer rows" means raw capture is not enabled for your organization.
3. On the computer: `python sensorbio_gesture.py inspect-db band-sessions.sqlite3` lists every stored page with each stream's CSV header. If the bridge answers "IMU format error", the header printed there is what the SDK actually sends, so adjust `parse_imu` accordingly.

Units are detected automatically (m/s², g, mg, or raw counts assuming the wrist was mostly at rest). To override, set `GESTURE_ACCEL_SCALE` to a multiplier to m/s² before starting Uvicorn, for example `9.80665` for g.

### Run it

Tap **Live monitor · auto-sync every 5 s** and keep the screen open. Start with the wrist steady in neutral for at least one second, then perform a gesture. Each recognized gesture appears under "Recent gestures" on the phone and as a JSON line on the computer, including `direction` and `action` (what ran).

## Bind gestures to actions

Edit `BINDINGS` in `backend/actions.py` and restart the bridge. Every event prints regardless; only gestures listed in BINDINGS also run something.

```python
BINDINGS = {
    "wrist_tilt_90": media("play_pause"),          # Windows media key
    "flick:+x": media("next"),                     # direction-specific binding wins over the plain name
    "flick:-x": media("previous"),
    "shake": media("mute"),
    "wrist_tilt_90:-y": webhook("http://localhost:5000/lights/toggle"),
    "flick": run("notepad.exe"),
}
```

Helpers: `media(key)` (Windows: play_pause, next, previous, stop, volume_up, volume_down, mute), `run(command)`, `webhook(url)`. Or write any function that takes the event dict.

Which physical motion is `+x` depends on how the band sits on your wrist. Do the gesture a few times, read the `direction` printed for each, then bind what you saw.

Safety rails: events older than `GESTURE_MAX_AGE_S` (default 30) are logged as stale and **not** run, because a sync can deliver a backlog of gestures from minutes ago. Set it to 0 to disable. `GESTURE_COOLDOWN_S` (default 1) limits repeat runs of one binding. An action that throws is logged and never makes the bridge reject a page.

## Tune and debug with real data

The bridge stores every page it receives. To re-run detection after changing a threshold, without moving the band again: `python sensorbio_gesture.py replay-db band-sessions.sqlite3` (prints events, runs no actions). Thresholds, as environment variables: `GESTURE_PEAK_G` (default 0.5, how hard a flick must be, lower is more sensitive) and `GESTURE_QUIET_MS` (default 500). `python sensorbio_gesture.py demo` runs synthetic gestures with no phone. Tests: `python -m unittest -v test_gestures`.

Events are committed to SQLite before their action runs, and the bridge stores the complete SDK pages, including streams beyond motion, so the SDK can safely acknowledge and delete an exported page. Each page is processed transactionally and duplicate deliveries are recognized, so a retried page does not fire its action twice. If you need an external action to survive a crash between commit and execution, add a durable outbox. Use `GESTURE_DB` to point at a fresh database for a fresh calibration, and one backend per wearer. Keep the development database on your computer.

## Known limits

- Latency is sync-bound (seconds), not real time. For anything faster you need a live IMU stream from Sensor Bio.
- Tilt is relative to the pose held at calibration. Rotation about the gravity axis cannot be inferred from an accelerometer alone. The band's separate gyroscope stream (`gyro`) is already forwarded to the bridge but not yet used.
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
