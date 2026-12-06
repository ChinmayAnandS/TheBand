"""Request a Sensor Bio raw export or analyze its emailed download link."""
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


@contextmanager
def open_csv(member):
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
                        if {"ts", "x", "y", "z"}.issubset(header):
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


def request_export(args):
    import httpx

    key = os.getenv("SENSORBIO_API_KEY") or getpass.getpass("Organization API key: ").strip()
    if not key:
        raise ValueError("An organization API key is required.")
    end = datetime.now(timezone.utc)
    params = {
        "target_email": args.email,
        "user_ids": args.user_id,
        "start_time": (end - timedelta(minutes=args.minutes)).isoformat(timespec="seconds"),
        "end_time": end.isoformat(timespec="seconds"),
        "data_to_download": "accel",
        "output_file_formats": "csv",
    }
    try:
        with httpx.Client(http2=True, timeout=30) as client:
            response = client.post(
                "https://api.sensorbio.com/v1/organizations/data-download/raw/send-request",
                params=params, headers={"Authorization": f"APIKey {key}"},
            )
    except httpx.RequestError:
        raise ValueError("Could not reach the Sensor Bio API.") from None
    if not response.is_success:
        raise ValueError(f"Sensor Bio returned HTTP {response.status_code}. "
                         "Confirm production raw-export access and the request parameters with Sensor Bio.")
    job = response.json()["job_id"]
    print(f"Export requested. Job {job}. Run analyze once the download email arrives.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    request = commands.add_parser("request")
    request.add_argument("--user-id", required=True)
    request.add_argument("--email", required=True)
    request.add_argument("--minutes", type=int, choices=range(1, 61), default=10, metavar="1–60")
    analyze = commands.add_parser("analyze")
    analyze.add_argument("--member")
    analyze.add_argument("--end", choices=("latest", "now"), default="latest")
    analyze.add_argument("--threshold", type=float, default=6.0)
    args = parser.parse_args()
    if args.command == "request":
        request_export(args)
        return
    if not math.isfinite(args.threshold) or args.threshold <= 0:
        parser.error("Threshold must be positive and finite.")
    samples = {}
    latest = None
    now = time.time_ns() // 1_000_000
    with open_csv(args.member) as source:
        reader = csv.DictReader(source)
        if not {"ts", "x", "y", "z"}.issubset(reader.fieldnames or []):
            raise ValueError("Expected a single wearer's accelerometer CSV with ts,x,y,z. ")
        for row in reader:
            try:
                stamp = int(row["ts"])
                axes = {axis: float(row[axis]) for axis in "xyz"}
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
    events = list(flicks(rows, args.threshold))
    for stamp in events:
        print(f"I detected a flick of the wrist. {datetime.fromtimestamp(stamp/1000, timezone.utc).isoformat()}")
    if not events:
        print("No wrist flick detected in this 60-second window.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, csv.Error, KeyError, ImportError, zipfile.BadZipFile) as error:
        sys.exit(str(error))
