#!/usr/bin/env python3
"""Focused tests for Codal Downloader v2.0.4. Run after applying the patch."""
from __future__ import annotations

import errno
import http.client
from email.message import Message
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError

SOURCE = Path(__file__).with_name("download_codal_corporate_actions.py")
if not SOURCE.exists():
    SOURCE = Path("scripts/research/adjustment/acquisition/download_codal_corporate_actions.py")
if not SOURCE.exists():
    raise RuntimeError(f"Cannot find downloader source: {SOURCE}")

spec = importlib.util.spec_from_file_location("codal_downloader_v204_tested", SOURCE)
if spec is None or spec.loader is None:
    raise RuntimeError(f"Cannot load downloader source: {SOURCE}")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class FakeResponse:
    status = 200

    def __init__(self, body=b"ok"):
        self._body = body
        self.headers = Message()
        self.headers["Content-Type"] = "application/pdf"
        self.headers["Content-Disposition"] = "attachment; filename=sample.pdf"

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, _size=-1):
        return self._body


class PacingAndRetryTests(unittest.TestCase):
    def setUp(self):
        mod._LAST_DOWNLOAD_HTTP_REQUEST_AT = None

    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_download_requests_are_spaced(self, urlopen_mock, sleep_mock):
        urlopen_mock.side_effect = [FakeResponse(), FakeResponse()]
        with mock.patch.object(mod.time, "monotonic", side_effect=[100.0, 100.5, 103.0]):
            mod.http_get("https://www.codal.ir/one", timeout=2, min_interval=3.0)
            mod.http_get("https://www.codal.ir/two", timeout=2, min_interval=3.0)
        sleep_mock.assert_called_once_with(2.5)
        self.assertEqual(urlopen_mock.call_count, 2)

    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_success_response_contains_request_metrics(self, urlopen_mock, _sleep_mock):
        urlopen_mock.side_effect = [
            ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"),
            FakeResponse(b"document"),
        ]
        body, headers, status = mod.http_get("https://www.codal.ir/test", timeout=2)
        self.assertEqual(body, b"document")
        self.assertEqual(status, 200)
        self.assertEqual(headers["_marketsage_request_attempts"], "2")
        self.assertEqual(headers["_marketsage_request_retries"], "1")

    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_http_429_is_not_retried(self, urlopen_mock, sleep_mock):
        headers = Message()
        headers["Retry-After"] = "10"
        urlopen_mock.side_effect = HTTPError(
            "https://www.codal.ir/test", 429, "Too Many Requests", headers, None
        )
        with self.assertRaises(HTTPError) as ctx:
            mod.http_get("https://www.codal.ir/test", timeout=2)
        self.assertEqual(urlopen_mock.call_count, 1)
        sleep_mock.assert_not_called()
        self.assertEqual(ctx.exception._codal_request_stats["request_attempts"], 1)

    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_incomplete_read_retries_and_records_three_attempts(self, urlopen_mock, sleep_mock):
        urlopen_mock.side_effect = http.client.IncompleteRead(b"partial", 10)
        with self.assertRaises(URLError) as ctx:
            mod.http_get("https://www.codal.ir/test", timeout=2)
        self.assertEqual(urlopen_mock.call_count, 3)
        self.assertEqual(sleep_mock.call_count, 2)
        self.assertEqual(ctx.exception._codal_request_stats["request_attempts"], 3)
        self.assertEqual(ctx.exception._codal_request_stats["request_retries"], 2)


class ManifestMetadataTests(unittest.TestCase):
    @mock.patch.object(mod, "write_immutable_bytes")
    @mock.patch.object(mod, "http_get")
    def test_actual_collision_safe_stored_name_and_metrics_are_recorded(
        self, http_get_mock, write_mock
    ):
        body = b"%PDF-1.4\nminimal test pdf\n%%EOF"
        headers = {
            "content-type": "application/pdf",
            "content-disposition": "attachment; filename=report.pdf",
            "_marketsage_request_attempts": "2",
            "_marketsage_request_retries": "1",
            "_marketsage_retry_wait_seconds": "1.0",
            "_marketsage_pacing_wait_seconds": "2.5",
        }
        http_get_mock.return_value = (body, headers, 200)
        with tempfile.TemporaryDirectory() as tmp:
            actual = Path(tmp) / "report.9f31c2.pdf"
            write_mock.return_value = actual
            target, error, _headers, validation = mod.write_download(
                "https://www.codal.ir/report.pdf", Path(tmp), "report.pdf", 10,
                request_interval=3.0,
            )
        self.assertIsNone(error)
        self.assertEqual(target, actual)
        self.assertEqual(validation["stored_filename"], "report.9f31c2.pdf")
        self.assertEqual(validation["stored_path"], str(actual))
        self.assertEqual(validation["request_attempts"], 2)
        self.assertEqual(validation["request_retries"], 1)
        self.assertEqual(validation["request_retry_wait_seconds"], 1.0)
        self.assertEqual(validation["request_pacing_wait_seconds"], 2.5)
        http_get_mock.assert_called_once_with(
            "https://www.codal.ir/report.pdf", timeout=10, min_interval=3.0
        )

    @mock.patch.object(mod, "http_get")
    def test_failed_transfer_metrics_are_written_to_validation(self, http_get_mock):
        failure = URLError("connection reset")
        failure._codal_request_stats = {
            "request_attempts": 3,
            "request_retries": 2,
            "request_retry_wait_seconds": 3.0,
            "request_pacing_wait_seconds": 4.0,
        }
        http_get_mock.side_effect = failure
        target, error, _headers, validation = mod.write_download(
            "https://www.codal.ir/report.pdf", Path("/tmp/not-used"), "report.pdf", 10,
            request_interval=3.0,
        )
        self.assertIsNone(target)
        self.assertIn("connection reset", error)
        self.assertEqual(validation["request_attempts"], 3)
        self.assertEqual(validation["request_retries"], 2)


class WiringTests(unittest.TestCase):
    def test_download_delay_cli_default_and_override(self):
        parser = mod.build_parser()
        defaults = parser.parse_args(["--symbols", "پارسیان"])
        custom = parser.parse_args(["--symbols", "پارسیان", "--download-delay", "1.25"])
        self.assertEqual(defaults.download_delay, 3.0)
        self.assertEqual(custom.download_delay, 1.25)

    @mock.patch.object(mod, "write_download")
    def test_download_letter_passes_independent_download_delay(self, write_mock):
        write_mock.return_value = (None, "test failure", {}, {"validation_status": "TRANSFER_ERROR"})
        mod.download_letter(
            {"PdfUrl": "DownloadFile.aspx?hs=test&ft=1005"},
            Path("/tmp/codal-test-letter"),
            timeout=10,
            download_html=False,
            download_delay=1.75,
        )
        self.assertEqual(write_mock.call_count, 1)
        self.assertEqual(write_mock.call_args.kwargs["request_interval"], 1.75)


if __name__ == "__main__":
    unittest.main(verbosity=2)
