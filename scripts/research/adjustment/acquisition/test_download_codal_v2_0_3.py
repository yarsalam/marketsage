#!/usr/bin/env python3
"""Focused v2.0.3 integration tests; run after applying the v2.0.3 patch."""
from __future__ import annotations

import errno
import http.client
from email.message import Message
from pathlib import Path
import importlib.util
import unittest
from unittest import mock
from urllib.error import HTTPError

SOURCE = Path(__file__).with_name("download_codal_corporate_actions.py")
if not SOURCE.exists():
    # Also support running this test from the repository root.
    SOURCE = Path("scripts/research/adjustment/acquisition/download_codal_corporate_actions.py")

spec = importlib.util.spec_from_file_location("codal_downloader_v203_tested", SOURCE)
if spec is None or spec.loader is None:
    raise RuntimeError(f"Cannot load downloader source: {SOURCE}")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class FakeResponse:
    status = 200

    def __init__(self, body=b"ok"):
        self._body = body
        self.headers = Message()
        self.headers["Content-Type"] = "application/octet-stream"

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, _size=-1):
        return self._body


class FilenameTests(unittest.TestCase):
    def test_rfc5987_utf8_persian_filename(self):
        name = "ثبت_افزایش_سرمایه.pdf"
        from urllib.parse import quote
        encoded = quote(name.encode("utf-8"))
        header = f"attachment; filename*=UTF-8''{encoded}"
        self.assertEqual(mod.extract_content_disposition_filename(header), name)
        result = mod.content_filename(
            {"content-disposition": header, "content-type": "application/pdf"},
            "https://www.codal.ir/DownloadFile.aspx?id=1", "fallback.pdf", "pdf"
        )
        self.assertEqual(result, name)

    def test_legacy_latin1_mojibake_is_repaired(self):
        header = 'attachment; filename="Ø«Ø¨Øª.pdf"'
        self.assertEqual(mod.extract_content_disposition_filename(header), "ثبت.pdf")
        result = mod.content_filename(
            {"content-disposition": header, "content-type": "application/pdf"},
            "https://www.codal.ir/DownloadFile.aspx?id=1", "fallback.pdf", "pdf"
        )
        self.assertEqual(result, "ثبت.pdf")

    def test_filename_provenance_helper_handles_absent_header(self):
        self.assertEqual(mod.extract_content_disposition_filename(""), "")


class RetryTests(unittest.TestCase):
    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_connection_reset_retried_then_succeeds(self, urlopen_mock, sleep_mock):
        urlopen_mock.side_effect = [
            ConnectionResetError(errno.ECONNRESET, "Connection reset by peer"),
            FakeResponse(b"document"),
        ]
        body, headers, status = mod.http_get("https://www.codal.ir/test", timeout=2)
        self.assertEqual(body, b"document")
        self.assertEqual(status, 200)
        self.assertEqual(urlopen_mock.call_count, 2)
        sleep_mock.assert_called_once_with(1.0)

    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_http_429_is_not_retried(self, urlopen_mock, sleep_mock):
        headers = Message()
        headers["Retry-After"] = "10"
        urlopen_mock.side_effect = HTTPError(
            "https://www.codal.ir/test", 429, "Too Many Requests", headers, None
        )
        with self.assertRaises(HTTPError):
            mod.http_get("https://www.codal.ir/test", timeout=2)
        self.assertEqual(urlopen_mock.call_count, 1)
        sleep_mock.assert_not_called()

    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_connection_reset_stops_after_three_attempts(self, urlopen_mock, sleep_mock):
        urlopen_mock.side_effect = ConnectionResetError(
            errno.ECONNRESET, "Connection reset by peer"
        )
        with self.assertRaises(ConnectionResetError):
            mod.http_get("https://www.codal.ir/test", timeout=2)
        self.assertEqual(urlopen_mock.call_count, 3)
        self.assertEqual(sleep_mock.call_count, 2)

    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_incomplete_read_retries_and_surfaces_as_urlerror(self, urlopen_mock, sleep_mock):
        from urllib.error import URLError
        urlopen_mock.side_effect = http.client.IncompleteRead(b"partial", 10)
        with self.assertRaises(URLError):
            mod.http_get("https://www.codal.ir/test", timeout=2)
        self.assertEqual(urlopen_mock.call_count, 3)
        self.assertEqual(sleep_mock.call_count, 2)

    @mock.patch.object(mod.time, "sleep")
    @mock.patch.object(mod, "urlopen")
    def test_http_400_is_not_retried(self, urlopen_mock, sleep_mock):
        headers = Message()
        urlopen_mock.side_effect = HTTPError(
            "https://www.codal.ir/test", 400, "Bad Request", headers, None
        )
        with self.assertRaises(HTTPError):
            mod.http_get("https://www.codal.ir/test", timeout=2)
        self.assertEqual(urlopen_mock.call_count, 1)
        sleep_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
