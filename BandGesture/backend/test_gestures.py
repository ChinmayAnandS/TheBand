"""Run: python -m unittest -v test_gestures   (bridge tests need fastapi + httpx installed)"""
import io
import json
import math
import os
import tempfile
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr

os.environ.setdefault("GESTURE_TOKEN", "test-token")

import actions
import sensorbio_gesture as sg
from sensorbio_gesture import G, Detector, synthetic

UP, SIDE = (0., 0., G), (G, 0., 0.)


def run(samples, detector=None):
    detector = detector or Detector()
    events = []
    with redirect_stderr(io.StringIO()):
        for ts, axes in samples:
            events += detector.feed(ts, axes)
        events += detector.flush()
    return events, detector


def hold(t, ms, axes, step=20):
    return [(t + i * step, axes) for i in range(ms // step)]


def names(events):
    return [e["event"] for e in events]


class DetectorTests(unittest.TestCase):
    def test_synthetic_sequence(self):
        events, _ = run(synthetic())
        self.assertEqual(names(events), ["wrist_tilt_90", "flick", "shake"])
        self.assertEqual(events[0]["direction"], "+x")
        self.assertEqual(events[1]["direction"], "+x")

    def test_flick_directions(self):
        for vec, expected in (((1.5 * G, 0, G), "+x"), ((-1.5 * G, 0, G), "-x"),
                              ((0, 1.5 * G, G), "+y"), ((0, -1.5 * G, G), "-y")):
            samples = hold(0, 1000, UP) + hold(1000, 60, vec) + hold(1060, 1000, UP)
            events, _ = run(samples)
            self.assertEqual(names(events), ["flick"], vec)
            self.assertEqual(events[0]["direction"], expected)

    def test_flick_works_without_calibration(self):
        events, d = run(hold(0, 600, UP) + hold(600, 60, (0, 0, 2.2 * G)) + hold(660, 800, UP))
        self.assertEqual(names(events), ["flick"])
        self.assertIsNone(d.reference)

    def test_tilt_directions_and_rearm(self):
        samples = hold(0, 1300, UP) + hold(1300, 600, (0, -G, 0)) + hold(1900, 600, UP) + hold(2500, 600, (-G, 0, 0))
        events, _ = run(samples)
        self.assertEqual([(e["event"], e["direction"]) for e in events],
                         [("wrist_tilt_90", "-y"), ("wrist_tilt_90", "-x")])

    def test_slow_tilt_is_not_a_jerk(self):
        arc = [(1300 + i * 20, (G * math.sin(math.radians(a)), 0, G * math.cos(math.radians(a))))
               for i, a in enumerate(range(0, 91, 3))]  # 90 degrees over 0.6 s, |a| constant
        events, _ = run(hold(0, 1300, UP) + arc + hold(1300 + 20 * len(arc), 800, SIDE))
        self.assertEqual(names(events), ["wrist_tilt_90"])

    def test_small_bumps_ignored(self):
        events, _ = run(hold(0, 1000, UP) + hold(1000, 60, (0.2 * G, 0, G)) + hold(1060, 1000, UP))
        self.assertEqual(events, [])

    def test_walking_does_not_fire(self):
        walk = [(1000 + i * 20, (0, 0, G + 0.8 * G * abs(math.sin(2 * math.pi * 1 * i * 0.02)))) for i in range(300)]
        events, _ = run(hold(0, 1000, UP) + walk + hold(7000, 1000, UP))
        self.assertEqual(events, [])

    def test_movement_without_prior_stillness_is_ignored(self):
        # a flick right after other activity (no 500 ms calm) is not a deliberate gesture
        noisy = hold(0, 200, (0.5 * G, 0, G))
        events, _ = run(noisy + hold(200, 60, (1.5 * G, 0, G)) + hold(260, 1000, UP))
        self.assertEqual(events, [])

    def test_two_flicks_one_second_apart(self):
        s = hold(0, 1000, UP) + hold(1000, 60, (1.5 * G, 0, G)) + hold(1060, 1000, UP) \
            + hold(2060, 60, (1.5 * G, 0, G)) + hold(2120, 1000, UP)
        events, _ = run(s)
        self.assertEqual(names(events), ["flick", "flick"])

    def test_duplicates_and_late_samples_ignored(self):
        samples = synthetic()
        events, d = run(samples)
        again = []
        for ts, axes in samples:
            again += d.feed(ts, axes)
        self.assertEqual(again, [])

    def test_state_survives_json_round_trip(self):
        samples = synthetic()
        cut = 40   # inside the first neutral hold
        with redirect_stderr(io.StringIO()):
            first = Detector()
            events = []
            for ts, axes in samples[:70]:
                events += first.feed(ts, axes)
            second = Detector()
            vars(second).update(json.loads(json.dumps(vars(first))))
            for ts, axes in samples[70:]:
                events += second.feed(ts, axes)
            events += second.flush()
        self.assertEqual(names(events), ["wrist_tilt_90", "flick", "shake"])


class UnitTests(unittest.TestCase):
    def stream(self, header, rows):
        return {"header": header, "rows": "".join(r + "\n" for r in rows)}

    def test_header_variants(self):
        for header in ("ts(ns),x,y,z", "ts(ns),accel_x,accel_y,accel_z", "ts(ns),AccX (m/s2),AccY (m/s2),AccZ (m/s2)",
                       "ts(ns),ax,ay,az", "ts(ns),accelerometer_x[g],accelerometer_y[g],accelerometer_z[g]"):
            out = sg.parse_imu(self.stream(header, ["2000000000,1,2,3", "1000000000,4,5,6"]))
            self.assertEqual(out, [(1000, (4.0, 5.0, 6.0)), (2000, (1.0, 2.0, 3.0))], header)

    def test_header_ignores_gyro_columns(self):
        out = sg.parse_imu(self.stream("ts(ns),ax,ay,az,gx,gy,gz", ["1000000,1,2,3,7,8,9"]))
        self.assertEqual(out, [(1, (1.0, 2.0, 3.0))])

    def test_bad_headers_rejected(self):
        for header in ("time,x,y,z", "ts(ns),a,b,c", "ts(ns),x,x,y,z"):
            with self.assertRaises(ValueError, msg=header):
                sg.parse_imu(self.stream(header, ["1,1,2,3"]))

    def test_unit_detection(self):
        for factor, label in ((1.0, "m/s²"), (1 / G, "g"), (1000 / G, "mg")):
            raw = [(i * 20, (0.0, 0.0, G * factor)) for i in range(50)]
            scale, unit = sg.choose_scale(raw)
            self.assertEqual(unit, label)
            self.assertAlmostEqual(scale * G * factor, G, places=6)

    def test_raw_counts_scaled_to_one_g(self):
        for counts_per_g in (16384.0, 8192.0, 4096.0, 2048.0, 512.0):
            raw = [(i * 20, (0.0, 0.0, counts_per_g)) for i in range(50)]
            scale, unit = sg.choose_scale(raw)
            self.assertAlmostEqual(counts_per_g * scale, G, places=6, msg=counts_per_g)
            self.assertIn("raw counts", unit)

    def test_synthetic_in_g_still_detected_end_to_end(self):
        raw = [(ts, tuple(v / G for v in axes)) for ts, axes in synthetic()]
        scale, _ = sg.choose_scale(raw)
        events, _ = run(sg.scaled(raw, scale))
        self.assertEqual(names(events), ["wrist_tilt_90", "flick", "shake"])


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.saved = (dict(actions.BINDINGS), actions.MAX_AGE_S, actions.COOLDOWN_S)
        actions._last_run.clear()
        self.calls = []
        actions.BINDINGS.clear()
        actions.BINDINGS.update({"flick": lambda e: self.calls.append(("any", e["direction"])),
                                 "flick:+x": lambda e: self.calls.append(("+x", e["direction"]))})
        actions.MAX_AGE_S, actions.COOLDOWN_S = 30, 1

    def tearDown(self):
        actions.BINDINGS.clear()
        actions.BINDINGS.update(self.saved[0])
        actions.MAX_AGE_S, actions.COOLDOWN_S = self.saved[1], self.saved[2]

    def fire(self, ts=None, direction="+x", execute=True):
        ts = int(time.time() * 1000) if ts is None else ts
        buf = io.StringIO()
        with redirect_stdout(buf):
            actions.dispatch({"event": "flick", "ts": ts, "direction": direction}, execute)
        return json.loads(buf.getvalue())

    def test_direction_binding_wins(self):
        self.assertTrue(self.fire()["action"].startswith("ran flick:+x"))
        self.assertEqual(self.calls, [("+x", "+x")])

    def test_falls_back_to_plain_name(self):
        self.assertTrue(self.fire(direction="-y")["action"].startswith("ran flick"))
        self.assertEqual(self.calls, [("any", "-y")])

    def test_stale_events_not_run(self):
        out = self.fire(ts=int(time.time() * 1000) - 120_000)
        self.assertIn("stale", out["action"])
        self.assertEqual(self.calls, [])

    def test_max_age_zero_disables_guard(self):
        actions.MAX_AGE_S = 0
        self.fire(ts=1000)
        self.assertEqual(len(self.calls), 1)

    def test_cooldown(self):
        now = int(time.time() * 1000)
        self.fire(ts=now)
        self.assertEqual(self.fire(ts=now + 300)["action"], "cooldown")
        self.fire(ts=now + 1500)
        self.assertEqual(len(self.calls), 2)

    def test_dry_run_and_no_binding(self):
        self.assertEqual(self.fire(execute=False)["action"], "dry run")
        actions.BINDINGS.clear()
        self.assertEqual(self.fire()["action"], "no binding")
        self.assertEqual(self.calls, [])

    def test_failing_action_does_not_raise(self):
        def boom(event):
            raise RuntimeError("nope")
        actions.BINDINGS["flick:+x"] = boom
        self.assertIn("action failed: nope", self.fire()["action"])

    def test_media_key_names_validated_up_front(self):
        with self.assertRaises(KeyError):
            actions.media("play")

    def test_webhook_rejects_non_http(self):
        with self.assertRaises(ValueError):
            actions.webhook("file:///etc/passwd")


class BridgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        import bridge
        cls.bridge = bridge
        cls.client = TestClient(bridge.app)
        cls.auth = {"Authorization": "Bearer test-token"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bridge.DB = os.path.join(self.tmp.name, "t.sqlite3")
        actions._last_run.clear()

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def page(samples, serial="BAND1", end=False, header="ts(ns),x,y,z", scale=1.0):
        rows = "".join(f"{ts * 1_000_000},{x * scale},{y * scale},{z * scale}\n" for ts, (x, y, z) in samples)
        return {"serial": serial, "end": end, "streams": {"imu": {"header": header, "rows": rows},
                                                          "ppg": {"header": "ts(ns),a", "rows": "1,2\n"}}}

    def post(self, body):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return self.client.post("/pages", json=body, headers=self.auth)

    def test_requires_token(self):
        self.assertEqual(self.client.post("/pages", json={}).status_code, 401)

    def test_split_across_pages_and_dedupe(self):
        base = int(time.time() * 1000) - 8000
        samples = synthetic(base)
        first, second = self.page(samples[:80]), self.page(samples[80:], end=True)
        r1 = self.post(first).json()
        self.assertEqual(r1["events"], [])
        self.assertTrue(r1["calibrated"])
        self.assertIn("imu rows", r1["info"])
        r2 = self.post(second).json()
        self.assertEqual([e["event"] for e in r2["events"]], ["wrist_tilt_90", "flick", "shake"])
        self.assertEqual(self.post(second).json(), r2)   # redelivery returns the stored result

    def test_actions_run_after_commit(self):
        calls = []
        saved = dict(actions.BINDINGS)
        actions.BINDINGS["wrist_tilt_90"] = lambda e: calls.append(e["direction"])
        try:
            base = int(time.time() * 1000) - 6000
            self.post(self.page(synthetic(base), end=True))
        finally:
            actions.BINDINGS.clear()
            actions.BINDINGS.update(saved)
        self.assertEqual(calls, ["+x"])

    def test_g_units_detected(self):
        base = int(time.time() * 1000) - 8000
        r = self.post(self.page(synthetic(base), end=True, scale=1 / G)).json()
        self.assertEqual([e["event"] for e in r["events"]], ["wrist_tilt_90", "flick", "shake"])
        self.assertIn("g", r["info"])

    def test_bad_header_is_422(self):
        r = self.post(self.page(synthetic(0)[:10], header="ts(ns),foo,bar,baz"))
        self.assertEqual(r.status_code, 422)
        self.assertIn("IMU format error", r.text)

    def test_page_without_imu_is_ok(self):
        r = self.post({"serial": "BAND1", "end": False, "streams": {"steps": {"header": "ts(ns),n", "rows": "1,2\n"}}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["samples"], 0)

    def test_inspect_and_replay_db(self):
        self.post(self.page(synthetic(int(time.time() * 1000) - 8000), end=True))
        for fn in (sg.inspect_db, sg.replay_db):
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                fn(self.bridge.DB)
            out = buf.getvalue()
            self.assertIn("imu", out) if fn is sg.inspect_db else self.assertIn("wrist_tilt_90", out)


if __name__ == "__main__":
    unittest.main()
