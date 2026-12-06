"""Request, download, and analyze Sensor Bio wrist-motion exports."""
import argparse
import csv
import getpass
import io
import math
import os
import tempfile
import zipfile
import sys
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen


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


SCHEMAS = (
    ("ts(ns)", ("accX", "accY", "accZ"), 1_000_000, 9.80665),
    ("ts", ("x", "y", "z"), 1, 1.0),
)


def schema(header):
    return next((spec for spec in SCHEMAS
                 if {spec[0], *spec[1]}.issubset(header or [])), None)


def tilts(rows):
    """Compare stable gravity vectors before and after a change of pose."""
    block = deque()
    neutral = None
    previous = None
    for row in rows:
        stamp = row["ts"]
        if previous is not None and stamp - previous > 120:
            neutral = None
            block.clear()
        previous = stamp
        vector = tuple(row[axis] for axis in "xyz")
        if abs(math.hypot(*vector) - 9.80665) > 1.5:
            block.clear()
            continue
        if block and math.dist(vector, block[0][1]) > 0.9:
            block.clear()
        block.append((stamp, vector))
        if stamp - block[0][0] < 400:
            continue
        mean = tuple(sum(axis) / len(block) for axis in zip(*(v for _, v in block)))
        unit = tuple(v / math.hypot(*mean) for v in mean)
        block.clear()
        if neutral is None:
            neutral = unit
            continue
        degrees = math.degrees(math.acos(max(-1, min(1, sum(a*b for a,b in zip(neutral, unit))))))
        if degrees >= 35:
            axes = "XYZ"
            old_axis = max(range(3), key=lambda i: abs(neutral[i]))
            new_axis = max(range(3), key=lambda i: abs(unit[i]))
            old = ("+" if neutral[old_axis] >= 0 else "-") + axes[old_axis]
            new = ("+" if unit[new_axis] >= 0 else "-") + axes[new_axis]
            yield stamp, (
                f"Your hand moved from position {old} to position {new} "
                f"(about {degrees:.0f}°)"
            )
            neutral = unit


@contextmanager
def open_csv(member, path=None):
    if path:
        with open(path, encoding="utf-8-sig", newline="") as source:
            yield source
        return
    url = getpass.getpass("Paste the emailed HTTPS download link: ").strip()
    if urlsplit(url).scheme != "https":
        raise ValueError("Use an HTTPS download link.")
    try:
        with urlopen(url, timeout=60) as response, tempfile.TemporaryFile() as data:
            while chunk := response.read(1024 * 1024):
                data.write(chunk)
            data.seek(0)
            if not zipfile.is_zipfile(data):
                data.seek(0)
                yield io.TextIOWrapper(data, encoding="utf-8-sig", newline="")
                return
            with zipfile.ZipFile(data) as archive:
                candidates = []
                for name in archive.namelist():
                    if name.lower().endswith(".csv"):
                        with archive.open(name) as raw:
                            header = next(csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig")), [])
                        if schema(header):
                            candidates.append(name)
                if member is None and len(candidates) == 1:
                    member = candidates[0]
                if member not in candidates:
                    raise ValueError("Select one accelerometer file with --member. Matching entries: "
                                     + (", ".join(candidates) or "none"))
                with archive.open(member) as raw:
                    yield io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")
    except URLError:
        raise ValueError("Download failed. Check that the emailed link is current.") from None


def request_export(args, client, key):
    import httpx

    end = datetime.now(timezone.utc)
    params = {
        "target_email": args.email,
        "user_ids": [args.user_id],
        "start_time": (end - timedelta(minutes=args.minutes)).isoformat(timespec="seconds"),
        "end_time": end.isoformat(timespec="seconds"),
        "data_to_download": ["accel"],
        "output_file_formats": ["csv"],
    }
    try:
        response = client.post(
            "https://api.sensorbio.com/v1/organizations/data-download/raw/send-request",
            json=params,
            headers={"Authorization": f"APIKey {key}"},
        )
    except httpx.RequestError:
        raise ValueError("Could not reach the Sensor Bio API.") from None
    if not response.is_success:
        detail = response.text.strip().replace(key, "[redacted]")
        retry_note = (
            " The request may still have been accepted; check your email before retrying."
            if response.status_code in (502, 503, 504) else ""
        )
        raise ValueError(
            f"Sensor Bio HTTP {response.status_code}: "
            f"{detail[:1500] or '(empty response body)'}{retry_note}"
        )
    result = response.json()
    if not isinstance(result, dict):
        raise ValueError("Sensor Bio returned an invalid export response.")
    job = result.get("job_id")
    if not job:
        raise ValueError("Sensor Bio did not return a job_id for the export request.")
    print(f"Export requested. Job {job}.")
    return job


def wait_for_export(client, key, job_id, timeout):
    import httpx

    deadline = time.monotonic() + timeout
    previous_status = None
    while True:
        try:
            response = client.get(
                "https://api.sensorbio.com/v1/organizations/job-status",
                params={"job_id": job_id},
                headers={"Authorization": f"APIKey {key}"},
            )
        except httpx.RequestError:
            raise ValueError("Could not reach the Sensor Bio job-status API.") from None
        if not response.is_success:
            detail = response.text.strip().replace(key, "[redacted]")
            raise ValueError(
                f"Sensor Bio job-status HTTP {response.status_code}: "
                f"{detail[:1500] or '(empty response body)'}"
            )
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError("Sensor Bio returned an invalid job-status response.")
        status = result.get("latest_status") or result.get("status")
        if not isinstance(status, str) or not status.strip():
            raise ValueError("Sensor Bio returned a job status without a status value.")
        status = status.strip().lower()
        if status != previous_status:
            print(f"Export job {job_id}: {status}.")
            previous_status = status
        if status in ("complete", "completed", "success", "succeeded"):
            return
        if status in ("failed", "error", "processing_err"):
            raise ValueError(f"Sensor Bio export job {job_id} ended with status {status}.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError(
                f"Timed out waiting for export job {job_id}; it may still be processing. "
                "Check your email before submitting another export."
            )
        time.sleep(min(10, remaining))


def api_key():
    key = os.getenv("SENSORBIO_API_KEY") or getpass.getpass("Organization API key: ").strip()
    if not key:
        raise ValueError("An organization API key is required.")
    return key


def analyze_export(args):
    if not math.isfinite(args.threshold) or args.threshold <= 0:
        raise ValueError("Threshold must be positive and finite.")
    samples = {}
    latest = None
    now = time.time_ns() // 1_000_000
    with open_csv(args.member, getattr(args, "sample", None)) as source:
        reader = csv.DictReader(source)
        spec = schema(reader.fieldnames)
        if spec is None:
            raise ValueError("Expected ts(ns),accX,accY,accZ or ts,x,y,z.")
        time_column, columns, divisor, scale = spec
        for row in reader:
            try:
                stamp = int(row[time_column]) // divisor
                axes = {axis: float(row[column]) * scale for axis, column in zip("xyz", columns)}
                if not all(map(math.isfinite, axes.values())):
                    raise ValueError()
            except (ValueError, TypeError):
                raise ValueError(f"Invalid accelerometer sample at CSV line {reader.line_num}.") from None
            if latest is None or stamp > latest:
                latest = stamp
            end = now if args.end == "now" else latest
            if end - 60_000 <= stamp <= end:
                samples[stamp] = dict(ts=stamp, **axes)
            if len(samples) > 20_000:
                samples = {t: s for t, s in samples.items() if t >= end - 60_000}
    if latest is None:
        print("The export contains no samples.")
        return
    end = now if args.end == "now" else latest
    rows = [samples[t] for t in sorted(samples) if end - 60_000 <= t <= end]
    if not rows:
        print("No cloud samples were recorded in the last 60 seconds.")
        return
    print(f"Checking {len(rows)} samples through {datetime.fromtimestamp(end/1000, timezone.utc).isoformat()}.")
    events = list(tilts(rows))
    events.extend((stamp, "I detected a flick of the wrist") for stamp in flicks(rows, args.threshold))
    if any("Your hand moved" in label for _, label in events):
        print("Positions are relative to the band sensor's X/Y/Z axes.")
    for stamp, label in sorted(events):
        print(f"{datetime.fromtimestamp(stamp/1000, timezone.utc).isoformat()}  {label}.")
    if not events:
        print("No wrist flick or sustained orientation change detected in this window.")


def add_export_arguments(command):
    command.add_argument("--user-id", required=True)
    command.add_argument("--email", required=True)
    command.add_argument(
        "--minutes", type=int, choices=range(1, 10081),
        default=1440, metavar="1–10080"
    )


def add_analysis_arguments(command, sample=False):
    command.add_argument("--member")
    if sample:
        command.add_argument("--sample", help="Optional local IMU recording for testing")
    command.add_argument("--end", choices=("latest", "now"), default="latest")
    command.add_argument("--threshold", type=float, default=6.0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    request = commands.add_parser("request", help="Request a raw export and email its download link")
    add_export_arguments(request)
    run = commands.add_parser("run", help="Request, wait for, download, and analyze an export")
    add_export_arguments(run)
    add_analysis_arguments(run)
    run.add_argument(
        "--poll-timeout", type=int, default=600,
        help="Maximum seconds to wait for the export job (default: 600)"
    )
    analyze = commands.add_parser("analyze", help="Download and analyze an emailed export link")
    add_analysis_arguments(analyze, sample=True)
    args = parser.parse_args()
    if args.command in ("request", "run"):
        if args.command == "run" and args.poll_timeout <= 0:
            parser.error("--poll-timeout must be positive.")
        if args.command == "run" and (
            not math.isfinite(args.threshold) or args.threshold <= 0
        ):
            parser.error("Threshold must be positive and finite.")
        import httpx

        if args.command == "run":
            print(
                "Note: Sensor Bio documents raw export as deprecated and "
                "supported only for EVO (legacy) devices."
            )
        key = api_key()
        try:
            with httpx.Client(http2=True, timeout=30) as client:
                job_id = request_export(args, client, key)
                if args.command == "run":
                    wait_for_export(client, key, job_id, args.poll_timeout)
        except httpx.RequestError:
            raise ValueError("Could not reach the Sensor Bio API.") from None
        if args.command == "run":
            print(f"Export complete. Check {args.email} for the HTTPS download link.")
            analyze_export(args)
        return
    analyze_export(args)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, csv.Error, KeyError, ImportError, zipfile.BadZipFile) as error:
        sys.exit(str(error))
