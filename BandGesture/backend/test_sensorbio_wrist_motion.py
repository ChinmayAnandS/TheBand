import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import sensorbio_wrist_motion as wrist_motion


class FakeResponse:
    is_success = True
    status_code = 200
    text = ""

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class FakeClient:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return next(self.responses)

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return next(self.responses)


class WristMotionTests(unittest.TestCase):
    def test_tilt_message_reports_band_axis_positions(self):
        gravity = 9.80665
        rows = [
            {"ts": stamp, "x": 0.0, "y": 0.0, "z": gravity}
            for stamp in range(0, 500, 20)
        ]
        rows.extend(
            {"ts": stamp, "x": gravity, "y": 0.0, "z": 0.0}
            for stamp in range(500, 1000, 20)
        )

        events = list(wrist_motion.tilts(rows))

        self.assertEqual(len(events), 1)
        self.assertEqual(
            events[0][1],
            "Your hand moved from position +Z to position +X (about 90°)",
        )

    def test_export_polling_waits_until_complete(self):
        client = FakeClient([
            FakeResponse({"latest_status": "processing"}),
            FakeResponse({"latest_status": "complete"}),
        ])
        output = io.StringIO()
        with patch("sensorbio_wrist_motion.time.sleep"), redirect_stdout(output):
            wrist_motion.wait_for_export(client, "test-key", "job-123", timeout=1)

        self.assertEqual(len(client.calls), 2)
        self.assertEqual(
            client.calls[0],
            (
                "https://api.sensorbio.com/v1/organizations/job-status",
                {
                    "params": {"job_id": "job-123"},
                    "headers": {"Authorization": "APIKey test-key"},
                },
            ),
        )
        self.assertIn("processing", output.getvalue())
        self.assertIn("complete", output.getvalue())

    def test_export_request_uses_csv_accelerometer_payload(self):
        client = FakeClient([FakeResponse({"job_id": "job-456"})])
        args = SimpleNamespace(
            email="wearer@example.com",
            user_id="wearer-123",
            minutes=60,
        )
        output = io.StringIO()
        with redirect_stdout(output):
            job_id = wrist_motion.request_export(args, client, "test-key")

        self.assertEqual(job_id, "job-456")
        url, request = client.calls[0]
        self.assertEqual(
            url,
            "https://api.sensorbio.com/v1/organizations/data-download/raw/send-request",
        )
        self.assertEqual(request["headers"], {"Authorization": "APIKey test-key"})
        self.assertEqual(request["json"]["target_email"], "wearer@example.com")
        self.assertEqual(request["json"]["user_ids"], ["wearer-123"])
        self.assertEqual(request["json"]["data_to_download"], ["accel"])
        self.assertEqual(request["json"]["output_file_formats"], ["csv"])
        self.assertIn("job-456", output.getvalue())


if __name__ == "__main__":
    unittest.main()
