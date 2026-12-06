"""Place beside bridge.py. Serve with python -m uvicorn wrist_flick:app.
Run python wrist_flick.py --watch in a second terminal. One band per monitor.
"""
import argparse
import getpass
import json
import math
import os
import sqlite3
import sys
import time
from collections import deque

import httpx
from fastapi import Depends, HTTPException
import bridge

app = bridge.app


def recent(serial, now_ms):
    """Incrementally index the bridge's immutable, appended pages in the same database."""
    db = sqlite3.connect(bridge.DB, timeout=60)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS flick_cursor(last_page INTEGER NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS flick_accel(
                serial TEXT, ts INTEGER, x REAL, y REAL, z REAL, PRIMARY KEY(serial,ts))""")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pages'").fetchone():
                return []
            cursor = db.execute("SELECT last_page FROM flick_cursor").fetchone()
            last = cursor[0] if cursor else 0
            start = now_ms - 60_000
            # Keep a short buffer so repeated queries near the window edge are inexpensive.
            for rowid, blob in db.execute("SELECT rowid,payload FROM pages WHERE rowid>? ORDER BY rowid", (last,)):
                page = json.loads(blob)
                imu = page["streams"].get("imu")
                if imu and not page["serial"].startswith("demo-"):
                    rows = ((page["serial"], ts, *v) for ts, v in bridge.imu_samples(imu)
                            if ts >= start-60_000)
                    db.executemany("INSERT OR IGNORE INTO flick_accel VALUES(?,?,?,?,?)", rows)
                last = rowid
            db.execute("DELETE FROM flick_cursor")
            db.execute("INSERT INTO flick_cursor VALUES(?)", (last,))
            db.execute("DELETE FROM flick_accel WHERE ts<?", (start-60_000,))
            if serial is None:
                bands = db.execute("SELECT DISTINCT serial FROM flick_accel WHERE ts BETWEEN ? AND ?",
                                   (start, now_ms)).fetchall()
                if len(bands) > 1:
                    raise HTTPException(409, "Multiple bands: use --serial " + " or ".join(b[0] for b in bands))
                if not bands:
                    return []
                serial = bands[0][0]
            return [dict(serial=serial, ts=t, x=x, y=y, z=z) for t,x,y,z in db.execute(
                "SELECT ts,x,y,z FROM flick_accel WHERE serial=? AND ts BETWEEN ? AND ? ORDER BY ts",
                (serial, start, now_ms))]
    finally:
        db.close()


@app.get("/accelerometer/recent", dependencies=[Depends(bridge.authorize)])
def accelerometer(serial: str | None = None):
    now = time.time_ns() // 1_000_000
    return {"from_ms": now-60_000, "to_ms": now, "samples": recent(serial, now)}


def flicks(rows, threshold):
    """Estimate a resting gravity vector; look for a brief excursion and opposing braking pulse."""
    baseline = deque()
    reference = None
    direction = None
    onset = 0
    previous = None
    blocked_until = 0
    for row in rows:
        ts = row["ts"]
        v = tuple(row[k] for k in ("x","y","z"))
        if previous is not None and not 0 < ts-previous <= 120:
            baseline.clear()
            reference = None
            direction = None
        previous = ts
        if ts < blocked_until:
            continue
        if direction is not None:
            delta = tuple(a-b for a,b in zip(v, reference))
            projection = sum(a*b for a,b in zip(delta,direction))
            if ts-onset > 350:
                direction = reference = None
                baseline.clear()
            elif ts-onset >= 20 and projection <= -threshold/2:
                yield ts
                blocked_until = ts+400
                direction = reference = None
                baseline.clear()
            continue
        if reference is not None:
            delta = tuple(a-b for a,b in zip(v,reference))
            length = math.hypot(*delta)
            if length >= threshold:
                onset = ts
                direction = tuple(a/length for a in delta)
                continue
        baseline.append((ts,v))
        while baseline and ts-baseline[0][0] > 240:
            baseline.popleft()
        reference = None
        if len(baseline) >= 3 and ts-baseline[0][0] >= 120:
            mean = tuple(sum(a)/len(baseline) for a in zip(*(p[1] for p in baseline)))
            if abs(math.hypot(*mean)-9.80665) < 2 and all(math.dist(p,mean)<2 for _,p in baseline):
                reference = mean


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial")
    parser.add_argument("--watch", action="store_true", help="Repeat every two seconds")
    parser.add_argument("--threshold", type=float, default=6.0, help="Initial pulse in m/s² (default 6)")
    args = parser.parse_args()
    if not math.isfinite(args.threshold) or args.threshold <= 0:
        parser.error("Use a positive finite threshold")
    token = os.getenv("GESTURE_TOKEN") or getpass.getpass("Bridge token: ")
    seen = set()
    status = None
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=120,
                      headers={"Authorization": "Bearer "+token}) as client:
        while True:
            response = client.get("/accelerometer/recent", params={"serial":args.serial} if args.serial else {})
            if response.is_error:
                sys.exit(f"Bridge HTTP {response.status_code}: {response.text[:250]}")
            window = response.json()
            samples = window["samples"]
            seen = {key for key in seen if key[1] >= window["from_ms"]}
            if samples:
                found = list(flicks(samples, args.threshold))
                for stamp in found:
                    key = (samples[0]["serial"],stamp)
                    if key not in seen:
                        print("I detected a flick of the wrist.", flush=True)
                        seen.add(key)
                state = "Monitoring wrist samples." if args.watch else "No flick detected in the available samples."
                if not args.watch and found:
                    return
            else:
                state = "No wrist samples received for the last 60 seconds."
            if state != status:
                print(state, flush=True)
                status = state
            if not args.watch:
                return
            time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except httpx.RequestError as error:
        sys.exit(f"Could not reach the bridge: {error}")
    except KeyboardInterrupt:
        pass
