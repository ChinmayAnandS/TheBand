"""What each gesture DOES. Edit BINDINGS below, then restart the bridge.

A binding key is a gesture name, optionally with a direction: "flick:+x" wins over "flick".
Gestures: wrist_tilt_90, flick, shake. Directions are sensor axes ("+x", "-y", ...). Which
physical motion is "+x" depends on how the band sits on your wrist, so run the gesture,
read the "direction" in the printed event, then bind that.

Safety rails (both configurable with environment variables):
  GESTURE_MAX_AGE_S   events older than this are logged but NOT run (default 30; 0 = no limit).
                      Band data arrives in batches after a sync, so a backlog can contain
                      gestures from minutes ago. You don't want those pressing play/pause now.
  GESTURE_COOLDOWN_S  minimum seconds between runs of the same binding (default 1).
"""
import json
import os
import shlex
import subprocess
import sys
import threading
import time
import urllib.request

MAX_AGE_S = float(os.getenv("GESTURE_MAX_AGE_S", "30"))
COOLDOWN_S = float(os.getenv("GESTURE_COOLDOWN_S", "1"))


# --- building blocks ---------------------------------------------------------
def run(command):
    """Run a program, e.g. run("notepad.exe") or run(["playerctl", "play-pause"]). Not run through a shell."""
    argv = shlex.split(command, posix=(os.name != "nt")) if isinstance(command, str) else list(command)

    def act(event):
        subprocess.Popen(argv)
    return act


def webhook(url, **extra):
    """POST the event as JSON to a URL (Home Assistant, IFTTT, your own service...)."""
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("webhook needs an http(s) URL")

    def act(event):
        body = json.dumps(dict(event, **extra)).encode()
        request = urllib.request.Request(url, body, {"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=3).close()
    return act


_MEDIA_KEYS = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2,
               "volume_up": 0xAF, "volume_down": 0xAE, "mute": 0xAD}


def media(key):
    """Press a media key (Windows): play_pause, next, previous, stop, volume_up, volume_down, mute."""
    code = _MEDIA_KEYS[key]

    def act(event):
        if sys.platform != "win32":
            print(f"media({key!r}) only works on Windows; skipped", file=sys.stderr)
            return
        import ctypes
        user32 = ctypes.windll.user32
        user32.keybd_event(code, 0, 0, 0)   # key down
        user32.keybd_event(code, 0, 2, 0)   # key up
    return act


def show(event):
    """Do nothing visible beyond the log line."""


# --- YOUR MAPPING: edit here -------------------------------------------------
# Every event is always printed. Only gestures listed here also run something.
BINDINGS = {
    # "wrist_tilt_90": media("play_pause"),
    # "flick:+x": media("next"),
    # "flick:-x": media("previous"),
    # "shake": media("mute"),
    # "wrist_tilt_90:-y": webhook("http://localhost:5000/lights/toggle"),
    # "flick": run("notepad.exe"),
}


# --- dispatcher (used by the bridge) --------------------------------------------
_lock = threading.Lock()
_last_run = {}


def dispatch(event, execute=True):
    """Print the event and, if it has a fresh binding, run it. Never raises."""
    age_s = (time.time() * 1000 - event["ts"]) / 1000
    name, direction = event["event"], event.get("direction")
    key = next((k for k in (f"{name}:{direction}", name) if k in BINDINGS), None)
    if key is None:
        outcome = "no binding"
    elif not execute:
        outcome = "dry run"
    elif MAX_AGE_S and age_s > MAX_AGE_S:
        outcome = f"stale ({age_s:.0f} s old), not run"
    else:
        with _lock:
            previous = _last_run.get(key)
            cooling = previous is not None and event["ts"] - previous < COOLDOWN_S * 1000
            if not cooling:
                _last_run[key] = event["ts"]
        if cooling:
            outcome = "cooldown"
        else:
            try:
                BINDINGS[key](event)
                outcome = f"ran {key}"
            except Exception as exc:  # a broken action must not make the bridge reject the page
                outcome = f"action failed: {exc}"
    print(json.dumps(dict(event, age_s=round(age_s, 1), action=outcome)), flush=True)
