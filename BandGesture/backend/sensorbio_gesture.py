"""Gesture detection for Sensor Bio band accelerometer data. Python 3.10+.

The detector, replay and inspect tools use only the standard library. `serve` also
needs fastapi and uvicorn. What each gesture DOES lives in actions.py.

Gestures (all work from accelerometer alone, no axis knowledge needed):
  wrist_tilt_90  hold neutral for 1 s (calibrates), then tilt ~90 degrees and hold 0.3 s
  flick          one short, sharp jerk from rest
  shake          sustained back-and-forth motion (0.6 to 3 s) from rest
Events carry a "direction" such as "+x" or "-y". That is the sensor axis of the flick, or
the axis gravity points along after a tilt, so one gesture can drive several actions.

Modes:
  demo               run synthetic gestures through the detector
  replay FILE.csv    replay a CSV with headers ts,x,y,z (ms, m/s^2)
  inspect-db DB      summarize pages saved by bridge.py: streams, headers, units, rate
  replay-db DB       re-run detection over saved pages (use after tuning thresholds)
  serve              minimal standalone receiver (bridge.py is the full one)
"""
import argparse
import csv
import io
import json
import math
import os
import re
import secrets
import sqlite3
import statistics
import sys
import time
from threading import Lock

import actions

G = 9.80665


def _tunable(name, default):
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        sys.exit(f"{name} must be a number, got {raw!r}")
    if not math.isfinite(value) or value <= 0:
        sys.exit(f"{name} must be a positive number, got {raw!r}")
    return value


GRAVITY_TOLERANCE = 0.15                          # |a| within 15% of 1 g counts as "steady"
PEAK_G = _tunable("GESTURE_PEAK_G", 0.5)          # |a| must deviate this far from 1 g to count as a jerk
QUIET_MS = _tunable("GESTURE_QUIET_MS", 500)      # stillness required before a flick/shake can start
SETTLE_MS = 300                                   # stillness that ends a burst
FLICK_MAX_MS = 400
SHAKE_MIN_MS = 600
SHAKE_MAX_MS = 3000                               # longer than this is walking or similar, not a gesture

_setting = os.getenv("GESTURE_ACCEL_SCALE", "auto").strip().lower()
if _setting == "auto":
    FIXED_SCALE = None
else:
    try:
        FIXED_SCALE = float(_setting)
    except ValueError:
        sys.exit("GESTURE_ACCEL_SCALE must be 'auto' or a number")
    if not math.isfinite(FIXED_SCALE) or FIXED_SCALE <= 0:
        sys.exit("GESTURE_ACCEL_SCALE must be 'auto' or a positive number")

# (multiplier to m/s^2, label). Picked by which one turns the median magnitude into ~1 g.
KNOWN_UNITS = ((1.0, "m/s²"), (G, "g"), (G / 1000, "mg"))


def parse_sample(row):
    ts = int(str(row["ts"]))
    axes = tuple(float(row[key]) for key in ("x", "y", "z"))
    if ts < 0 or not all(math.isfinite(v) for v in axes):
        raise ValueError("Expected a nonnegative millisecond timestamp and finite axes")
    return ts, axes


def angle(a, b):
    cosine = sum(x * y for x, y in zip(a, b)) / (math.hypot(*a) * math.hypot(*b))
    return math.degrees(math.acos(max(-1, min(1, cosine))))


def _dominant(vec):
    i = max(range(3), key=lambda k: abs(vec[k]))
    return ("+" if vec[i] >= 0 else "-") + "xyz"[i]


# ---------------------------------------------------------------------------
# Reading the SDK's raw IMU CSV
# ---------------------------------------------------------------------------
_AXIS = re.compile(r"^(?:imu)?(?:acc(?:el(?:erometer)?)?|a)?([xyz])$")


def parse_imu(stream):
    """{"header": "ts(ns),x,y,z", "rows": "..."} -> [(ts_ms, (x, y, z))], sorted, in the band's own units."""
    header = next(csv.reader([stream["header"]]))
    if header[0].strip().lower() != "ts(ns)":
        raise ValueError(f"Expected ts(ns) first, received {header}")
    labels = [re.sub(r"[^a-z]", "", re.split(r"[([]", h.lower().strip())[0]) for h in header]
    positions = []
    for axis in "xyz":
        matches = [i for i, label in enumerate(labels) if i > 0 and (m := _AXIS.match(label)) and m.group(1) == axis]
        if len(matches) != 1:
            raise ValueError(f"Cannot identify the {axis} accelerometer column in {header}")
        positions.append(matches[0])
    samples = []
    for row in csv.reader(io.StringIO(stream["rows"])):
        if row:
            axes = tuple(float(row[i]) for i in positions)
            if all(math.isfinite(v) for v in axes):
                samples.append((int(row[0]) // 1_000_000, axes))
    return sorted(samples, key=lambda s: s[0])


def choose_scale(samples):
    """Return (multiplier to m/s^2, unit label). The median magnitude of a wrist at rest is ~1 g."""
    if FIXED_SCALE is not None:
        return FIXED_SCALE, f"x{FIXED_SCALE:g} (configured)"
    median = statistics.median(math.hypot(*axes) for _, axes in samples)
    if not median > 0:
        raise ValueError("Accelerometer magnitude is zero, cannot infer units")
    for scale, unit in KNOWN_UNITS:
        if abs(median * scale - G) <= 0.15 * G:
            return scale, unit
    return G / median, f"raw counts (~{median:.0f} per g)"


def scaled(samples, scale):
    return [(ts, (x * scale, y * scale, z * scale)) for ts, (x, y, z) in samples]


def describe_imu(samples):
    """Human-readable facts about one page of raw IMU samples."""
    if not samples:
        return "no imu rows"
    span = (samples[-1][0] - samples[0][0]) / 1000
    rate = f"{(len(samples) - 1) / span:.0f} Hz" if span > 0 else "rate unknown"
    try:
        _, unit = choose_scale(samples)
    except ValueError as exc:
        unit = str(exc)
    return f"{len(samples)} imu rows, {span:.1f} s, ~{rate}, units look like {unit}"


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------
class Detector:
    """One per wearer. Feed samples in time order, in m/s^2. State is JSON-serializable (vars())."""

    def __init__(self):
        self.last = -1
        self.scale = None        # unit multiplier chosen for this wearer's stream, filled by the caller
        self.unit = None
        # tilt (pose) detector
        self.reference = None
        self.armed = True
        self.clear_hold()
        # flick / shake detector
        self.rest = None         # last steady sample, used to read the direction of a flick
        self.calm_since = None
        self.spell_ok = False    # the current movement started after real stillness
        self.burst = None
        self.in_lobe = False

    def clear_hold(self):
        self.start = None
        self.anchor = None
        self.count = 0
        self.total = [0., 0., 0.]

    def feed(self, ts, axes):
        """Returns a list of events (usually empty)."""
        if ts <= self.last:  # duplicate or late packets, including batch retries
            return []
        events = []
        if self.burst and ts - self.burst["last"] >= SETTLE_MS:
            self._add(events, self._finish_burst())
        if ts - self.last > 200:  # a gap: nothing carries across it
            self.clear_hold()
            self.calm_since = None
            self.spell_ok = False
            self.burst = None
            self.in_lobe = False
        self.last = ts
        self._add(events, self._motion(ts, axes))
        self._add(events, self._pose(ts, axes))
        return events

    def flush(self):
        """Call when the stream ends so a burst still pending is judged."""
        events = []
        if self.burst:
            self._add(events, self._finish_burst())
        return events

    @staticmethod
    def _add(events, event):
        if event:
            events.append(event)

    # -- flick / shake -----------------------------------------------------
    def _motion(self, ts, axes):
        dev = abs(math.hypot(*axes) - G) / G   # rotation never changes |a|, so tilts cannot look like jerks
        if dev < GRAVITY_TOLERANCE:
            self.rest = list(axes)
            if self.calm_since is None:
                self.calm_since = ts
            self.in_lobe = False
            return None
        if self.calm_since is not None:
            if self.burst is None:
                self.spell_ok = ts - self.calm_since >= QUIET_MS
            self.calm_since = None
        if not self.spell_ok:
            return None
        if self.burst is None:
            self.burst = {"start": ts, "last": ts, "lobes": 0, "peak": 0.0, "first_peak": 0.0, "vec": None}
        burst = self.burst
        burst["last"] = ts
        if dev >= PEAK_G:
            if not self.in_lobe:
                self.in_lobe = True
                burst["lobes"] += 1
            burst["peak"] = max(burst["peak"], dev)
            if burst["lobes"] == 1 and dev > burst["first_peak"]:
                burst["first_peak"] = dev
                burst["vec"] = [a - r for a, r in zip(axes, self.rest or axes)]
        elif dev < PEAK_G / 2:
            self.in_lobe = False
        return None

    def _finish_burst(self):
        burst, self.burst = self.burst, None
        self.spell_ok = False
        self.in_lobe = False
        if not burst or burst["peak"] < PEAK_G:
            return None
        duration = burst["last"] - burst["start"]
        if duration <= FLICK_MAX_MS and burst["lobes"] <= 3:
            name = "flick"
        elif SHAKE_MIN_MS <= duration <= SHAKE_MAX_MS and burst["lobes"] >= 4:
            name = "shake"
        else:
            return None
        event = {"event": name, "ts": burst["start"], "peak_g": round(burst["peak"], 2), "duration_ms": duration}
        if name == "flick" and burst["vec"]:
            event["direction"] = _dominant(burst["vec"])
        return event

    # -- tilt --------------------------------------------------------------
    def _pose(self, ts, axes):
        if abs(math.hypot(*axes) - G) > GRAVITY_TOLERANCE * G:
            self.clear_hold()
            return None
        if self.anchor is None or angle(axes, self.anchor) > 5:
            self.clear_hold()
            self.anchor = axes
            self.start = ts
        self.count += 1
        for i, v in enumerate(axes):
            self.total[i] += v
        hold_ms = ts - self.start
        if self.reference is None:
            if hold_ms >= 1000:
                self.reference = tuple(v / self.count for v in self.total)
                print("Neutral pose calibrated", file=sys.stderr, flush=True)
                self.clear_hold()
            return None
        if hold_ms < 300:
            return None
        degrees = angle(self.reference, self.total)
        if degrees <= 20:
            self.armed = True
        elif self.armed and 80 <= degrees <= 100:
            self.armed = False
            norm = math.hypot(*self.total)
            return {"event": "wrist_tilt_90", "ts": ts, "angle_deg": round(degrees, 1),
                    "direction": _dominant(self.total), "pose": [round(v / norm, 2) for v in self.total]}
        return None


def process(detector, samples, execute=True):
    events = []
    for ts, axes in samples:
        for event in detector.feed(ts, axes):
            events.append(event)
            actions.dispatch(event, execute)
    return events


def on_gesture(event):
    """Kept for older code. Edit BINDINGS in actions.py instead."""
    actions.dispatch(event)


# ---------------------------------------------------------------------------
# Synthetic gestures (demo, tests, and what the phone's test buttons send)
# ---------------------------------------------------------------------------
def synthetic(start_ms=0, step_ms=20):
    """neutral, tilt, neutral, flick, neutral, shake, neutral. Returns [(ts_ms, axes)] in m/s^2."""
    out, t = [], start_ms

    def hold(ms, axes):
        nonlocal t
        for _ in range(ms // step_ms):
            out.append((t, axes))
            t += step_ms

    up, side = (0., 0., G), (G, 0., 0.)
    hold(1300, up)
    hold(1100, side)                      # tilt
    hold(1100, up)
    hold(60, (1.5 * G, 0., G))            # flick: push out, brake
    hold(60, (-1.0 * G, 0., G))
    hold(1100, up)
    for i in range(50):                   # shake: 1 s at 5 Hz along z
        out.append((t, (0., 0., G + G * math.sin(2 * math.pi * 5 * i * step_ms / 1000))))
        t += step_ms
    hold(1000, up)
    return out


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def _pages(db):
    conn = sqlite3.connect(db)
    try:
        yield from conn.execute("SELECT rowid, payload FROM pages ORDER BY rowid")
    finally:
        conn.close()


def inspect_db(db):
    for rowid, payload in _pages(db):
        page = json.loads(payload)
        streams = page.get("streams", {})
        counts = ", ".join(f"{n}={s['rows'].count(chr(10))}" for n, s in streams.items()) or "none"
        print(f"page {rowid} serial={page.get('serial')} end={page.get('end')} streams: {counts}")
        for name, stream in streams.items():
            print(f"    {name}: header {stream['header']}")
        if "imu" in streams:
            try:
                print("    imu:", describe_imu(parse_imu(streams["imu"])))
            except (ValueError, IndexError, KeyError, csv.Error) as exc:
                print("    imu: cannot parse:", exc)


def replay_db(db):
    detectors = {}
    for rowid, payload in _pages(db):
        page = json.loads(payload)
        serial = page.get("serial")
        detector = detectors.setdefault(serial, Detector())
        if "imu" in page.get("streams", {}):
            samples = parse_imu(page["streams"]["imu"])
            if samples:
                if detector.scale is None:
                    detector.scale, detector.unit = choose_scale(samples)
                process(detector, scaled(samples, detector.scale), execute=False)
        if page.get("end") is True:
            for event in detector.flush():
                actions.dispatch(event, execute=False)
            detectors.pop(serial, None)
    for serial, detector in detectors.items():
        for event in detector.flush():
            actions.dispatch(event, execute=False)
        if detector.reference is None:
            print(f"{serial}: never found a steady one-second neutral pose, tilt gestures need one",
                  file=sys.stderr)


def serve(host, port):
    import uvicorn
    from fastapi import FastAPI, Header, HTTPException

    token = os.environ.get("GESTURE_TOKEN")
    if not token:
        sys.exit("Set GESTURE_TOKEN to your own app secret.")
    app = FastAPI()
    detector = Detector()
    lock = Lock()

    @app.post("/samples")
    def ingest(rows: list[dict], authorization: str = Header(default="")):
        if not secrets.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
            raise HTTPException(401, "Invalid receiver token")
        if not 1 <= len(rows) <= 1000:
            raise HTTPException(422, "Send 1 to 1000 samples per batch")
        try:
            samples = [parse_sample(row) for row in rows]
        except (ValueError, KeyError, TypeError, OverflowError):
            raise HTTPException(422, "Expected ts (integer ms) and numeric x, y, z (m/s²)")
        if any(b[0] < a[0] for a, b in zip(samples, samples[1:])):
            raise HTTPException(422, "Send samples in timestamp order")
        with lock:
            return {"events": process(detector, samples), "calibrated": detector.reference is not None}

    uvicorn.run(app, host=host, port=port)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("demo")
    modes.add_parser("replay").add_argument("csv_file")
    modes.add_parser("inspect-db").add_argument("db")
    modes.add_parser("replay-db").add_argument("db")
    server = modes.add_parser("serve")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.mode == "serve":
        serve(args.host, args.port)
    elif args.mode == "demo":
        detector = Detector()
        process(detector, synthetic(int(time.time() * 1000) - 8000), execute=False)
        for event in detector.flush():
            actions.dispatch(event, execute=False)
    elif args.mode == "inspect-db":
        inspect_db(args.db)
    elif args.mode == "replay-db":
        replay_db(args.db)
    else:
        with open(args.csv_file, newline="", encoding="utf-8-sig") as source:
            reader = csv.DictReader(source)
            if not {"ts", "x", "y", "z"}.issubset(reader.fieldnames or []):
                sys.exit("Expected accelerometer CSV with headers ts,x,y,z")
            detector = Detector()
            for row in reader:
                try:
                    process(detector, [parse_sample(row)], execute=False)
                except (ValueError, TypeError, OverflowError) as exc:
                    sys.exit(f"Invalid sample at CSV line {reader.line_num}: {exc}")
            for event in detector.flush():
                actions.dispatch(event, execute=False)
            if detector.reference is None:
                sys.exit("No steady one-second neutral pose found. Check units and sampling gaps.")


if __name__ == "__main__":
    main()
