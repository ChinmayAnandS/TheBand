"""Single-wearer development bridge. Bind to loopback and use adb reverse."""
import csv
import hashlib
import json
import os
import secrets
import sqlite3

import actions
import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from sensorbio_gesture import Detector, choose_scale, describe_imu, parse_imu, scaled

app = FastAPI()
DB = os.getenv("GESTURE_DB", "band-sessions.sqlite3")


def authorize(authorization: str = Header(default="")):
    token = os.environ.get("GESTURE_TOKEN")
    if not token or not secrets.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
        raise HTTPException(401, "Invalid bridge token")


@app.post("/sdk/token", dependencies=[Depends(authorize)])
async def mint_token():
    key = os.getenv("SENSORBIO_SDK_KEY")
    org = os.getenv("SENSORBIO_API_KEY")
    user = os.getenv("GESTURE_USER_ID")
    if not user or not (key or org):
        raise HTTPException(503, "Set GESTURE_USER_ID and a Sensor Bio credential on the backend")
    auth = f"SDKKey {key}" if key else f"APIKey {org}"
    payload = {}
    if not key and os.getenv("SENSORBIO_SDK_KEY_ID"):
        payload["sdk_key_id"] = os.environ["SENSORBIO_SDK_KEY_ID"]
    try:
        async with httpx.AsyncClient(http2=True, timeout=15) as client:
            result = await client.post("https://api.sensorbio.com/sdk/v1/token",
                                       headers={"Authorization": auth}, json=payload)
        result.raise_for_status()
        body = result.json()
        return JSONResponse({"organization_id": body["organization_id"], "sdk_token": body["sdk_token"],
                             "user_id": user}, headers={"Cache-Control": "no-store"})
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f"Sensor Bio token exchange returned HTTP {exc.response.status_code}") from exc
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(502, "Sensor Bio token exchange unavailable or unexpected response") from exc


@app.post("/pages", dependencies=[Depends(authorize)])
def receive(page: dict):
    serial = page.get("serial")
    streams = page.get("streams")
    if not isinstance(serial, str) or not serial or not isinstance(streams, dict):
        raise HTTPException(422, "Expected serial and streams")
    blob = json.dumps(page, separators=(",", ":"), sort_keys=True).encode()
    digest = hashlib.sha256(blob).hexdigest()
    try:
        raw = parse_imu(streams["imu"]) if "imu" in streams else []
    except (IndexError, KeyError, TypeError, ValueError, csv.Error) as exc:
        # The SDK retains this page on a non-2xx response.
        raise HTTPException(422, f"IMU format error: {exc}") from exc
    events = []
    conn = sqlite3.connect(DB, timeout=30)
    try:
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS pages(id TEXT PRIMARY KEY, payload BLOB, result TEXT)")
            conn.execute("CREATE TABLE IF NOT EXISTS detectors(serial TEXT PRIMARY KEY, state TEXT)")
            conn.execute("BEGIN IMMEDIATE")
            found = conn.execute("SELECT result FROM pages WHERE id=?", (digest,)).fetchone()
            if found:
                return json.loads(found[0])
            detector = Detector()
            saved = conn.execute("SELECT state FROM detectors WHERE serial=?", (serial,)).fetchone()
            if saved:
                vars(detector).update(json.loads(saved[0]))
            samples = []
            if raw:
                try:
                    if detector.scale is None:
                        scale, unit = choose_scale(raw)
                        if len(raw) >= 10:  # too little data is a weak basis to remember a unit
                            detector.scale, detector.unit = scale, unit
                    else:
                        scale = detector.scale
                except ValueError as exc:
                    raise HTTPException(422, f"IMU unit error: {exc}") from exc
                samples = scaled(raw, scale)
            for ts, axes in samples:
                events.extend(detector.feed(ts, axes))
            if page.get("end") is True:
                events.extend(detector.flush())
            info = ", ".join(f"{name}={stream['rows'].count(chr(10))}" for name, stream in streams.items()
                             if isinstance(stream, dict) and isinstance(stream.get("rows"), str)) or "no streams"
            info = f"streams: {info}; " + describe_imu(raw)
            result = {"samples": len(samples), "events": events,
                      "calibrated": detector.reference is not None, "info": info}
            conn.execute("INSERT INTO pages VALUES(?,?,?)", (digest, blob, json.dumps(result)))
            if page.get("end") is True:
                conn.execute("DELETE FROM detectors WHERE serial=?", (serial,))
            else:
                conn.execute("INSERT OR REPLACE INTO detectors VALUES(?,?)", (serial, json.dumps(vars(detector))))
    finally:
        conn.close()
    print(f"[page] serial={serial} {info}", flush=True)
    for event in events:
        actions.dispatch(dict(event, serial=serial))
    return result
