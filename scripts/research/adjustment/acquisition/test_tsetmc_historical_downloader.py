from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("marketsage_tsetmc_historical_downloader.py")
SPEC = importlib.util.spec_from_file_location("marketsage_tsetmc_downloader_under_test", SCRIPT)
assert SPEC and SPEC.loader
downloader = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(downloader)


class SmallKeepAliveResponse:
    status = 200
    headers = {"Content-Type": "application/json"}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read1(self, amount: int) -> bytes:
        assert amount == 8192
        return b'{"ok":true}'

    def read(self, _amount: int = -1) -> bytes:
        raise AssertionError("probe must use read1 when the response supports it")


def test_probe_reads_available_bytes_without_waiting_for_eof_or_full_buffer():
    metrics = []
    with patch.object(downloader, "urlopen", return_value=SmallKeepAliveResponse()):
        result = downloader.probe(
            "https://example.invalid/probe",
            timeout=1,
            retries=0,
            pace=0,
            metrics=metrics,
        )

    assert result["result"] == "HTTP_OK"
    assert result["sample_bytes"] == len(b'{"ok":true}')
    assert metrics[0]["result"] == "HTTP_OK"
