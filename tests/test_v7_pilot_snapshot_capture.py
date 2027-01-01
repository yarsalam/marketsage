from datetime import date
import gzip

import pytest

from scripts.research.adjustment.acquisition.capture_pilot_snapshot import (
    CaptureError, jalali_to_gregorian, parse_tsetmc_daily_date, parse_last_day,
    parse_chart, derive_row, selection_eligible, record_manifest_classification,
    validate_artifact_hashes,
)


def test_jalali_conversion_known_market_date():
    assert jalali_to_gregorian(1401, 12, 28) == date(2023, 3, 19)


def test_parse_last_possible_trading_day():
    assert parse_last_day("14051208;14051007") == jalali_to_gregorian(1405, 12, 8)

def test_parse_last_possible_trading_day_gregorian_duplicate_pair():
    assert parse_last_day("20261229;20261229") == date(2026, 12, 29)


@pytest.mark.parametrize("payload", [
    "2026/12/29",
    "2026-12-29",
    "LastPossibleDeven=20261229;20261229",
])
def test_parse_last_possible_trading_day_gregorian_variants(payload):
    assert parse_last_day(payload) == date(2026, 12, 29)

@pytest.mark.parametrize("payload", [
    "1405/12/08",
    "1405-12-08",
    "۱۴۰۵/۱۲/۰۸",
    "١٤٠٥-١٢-٠٨",
    "LastPossibleDeven=14051208;14051007",
])
def test_parse_last_possible_trading_day_format_variants(payload):
    assert parse_last_day(payload) == jalali_to_gregorian(1405, 12, 8)


def test_parse_last_possible_trading_day_reports_unrecognized_payload():
    with pytest.raises(CaptureError, match="response preview"):
        parse_last_day("<html>blocked</html>")


def test_last_day_evidence_preserves_existing_response_for_same_market_date(tmp_path):
    from scripts.research.adjustment.acquisition.capture_pilot_snapshot import (
        persist_last_day_evidence, sha,
    )

    path = tmp_path / "last_possible_trading_day.response"
    original = b"20261230;20261229"
    path.write_bytes(original)

    result = persist_last_day_evidence(
        path, b"20261230;20261230", date(2026, 12, 30)
    )

    assert path.read_bytes() == original
    assert result["sha256"] == sha(original)
    assert result["bytes"] == len(original)


def test_last_day_evidence_rejects_market_date_change_without_overwriting(tmp_path):
    from scripts.research.adjustment.acquisition.capture_pilot_snapshot import (
        persist_last_day_evidence,
    )

    path = tmp_path / "last_possible_trading_day.response"
    original = b"20261229;20261229"
    path.write_bytes(original)

    with pytest.raises(CaptureError, match="stored LastPossibleDeven response"):
        persist_last_day_evidence(
            path, b"20261230;20261230", date(2026, 12, 30)
        )

    assert path.read_bytes() == original


def test_last_day_evidence_creates_new_capture_artifact_atomically(tmp_path):
    from scripts.research.adjustment.acquisition.capture_pilot_snapshot import (
        persist_last_day_evidence, sha,
    )

    path = tmp_path / "raw" / "last_possible_trading_day.response"
    current = b"20261230;20261230"

    result = persist_last_day_evidence(path, current, date(2026, 12, 30))

    assert path.read_bytes() == current
    assert result["sha256"] == sha(current)
    assert result["bytes"] == len(current)


def test_chart_parser_rejects_html():
    with pytest.raises(CaptureError, match="empty or HTML"):
        parse_chart(b"<html>challenge</html>")


def test_chart_parser_preserves_zero_volume_rows():
    rows = parse_chart(b"20261227,100,90,95,98,0,97;")
    assert len(rows) == 1
    assert rows[0]["volume"] == 0


def test_chart_parser_decompresses_gzip_response():
    wire_bytes = gzip.compress(b"20261227,100,90,95,98,123,97;")
    rows = parse_chart(wire_bytes)
    assert len(rows) == 1
    assert rows[0]["date"] == date(2026, 12, 27)
    assert rows[0]["volume"] == 123


def test_chart_parser_reports_invalid_gzip_response():
    with pytest.raises(CaptureError, match="invalid gzip payload"):
        parse_chart(b"\x1f\x8bnot-a-valid-gzip-stream")


def test_derive_refuses_missing_identity_verification():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123", "isin": "IRO1TEST0001",
        "company_name": "Test", "sector_code": "1234",
    }
    with pytest.raises(CaptureError, match="identity/info responses lack"):
        derive_row(candidate, {"A0": [{"date": date(2026, 12, 27), "volume": 1, "close": 10}],
                               "A1": [{"date": date(2026, 12, 27)}], "DAILY": [], "PA": [], "SC": [],
                               "IDENTITY": {}, "INFO": {}}, date(2026, 12, 27))


def test_a0_a1_history_date_mismatch_becomes_data_quality_gap():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123", "isin": "IRO1TEST0001",
        "company_name": "Test", "sector_code": "1234",
    }
    bodies = {
        "A0": [{"date": date(2026, 12, 27), "volume": 1, "close": 10}],
        "A1": [{"date": date(2026, 12, 26), "volume": 1, "close": 10}],
        "DAILY": [], "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001",
            "cIsin": "IRO1TEST0001",
            "sector": {"cSecVal": "12 "},
            "subSector": {"cSoSecVal": 1234},
        },
        "INFO": {"insCode": "123", "zTitad": 1000},
    }
    row = derive_row(candidate, bodies, date(2026, 12, 27))
    assert row["data_gap_days"] == 20
    assert "A1" not in row["source_coverage"]


def test_acquire_symbol_refetches_invalid_cached_a0_and_preserves_original(tmp_path, monkeypatch):
    from scripts.research.adjustment.acquisition import capture_pilot_snapshot as capture

    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    folder = tmp_path / candidate["slug"]
    folder.mkdir()
    target = folder / "a0.response"
    target.write_bytes(b"<html>temporary block</html>")

    def fake_request(url, timeout, retries, pace):
        if "t=ph&a=0" in url or "t=ph&a=1" in url:
            return b"20261227,100,90,95,98,1,97;"
        if "GetClosingPriceDailyList" in url:
            return b'{"closingPriceDaily":[]}'
        if "GetPriceAdjustList" in url:
            return b'{"priceAdjust":[]}'
        if "GetInstrumentShareChange" in url:
            return b'{"instrumentShareChange":[]}'
        if "GetInstrumentIdentity" in url:
            return b'{"instrumentIdentity":{"instrumentID":"IRO1TEST0001","cIsin":"IRO1TEST0001","subSector":{"cSoSecVal":1234}}}'
        if "GetInstrumentInfo" in url:
            return b'{"instrumentInfo":{"insCode":"123"}}'
        if "GetPreparedDataByInsCode" in url:
            return b'{"preparedData":[]}'
        raise AssertionError(url)

    monkeypatch.setattr(capture, "request", fake_request)
    bodies, coverage, errors, warnings, artifacts = capture.acquire_symbol(
        candidate, tmp_path, timeout=1, retries=0, pace=0
    )
    assert bodies["A0"][0]["volume"] == 1
    assert errors == []
    assert target.read_bytes() == b"20261227,100,90,95,98,1,97;"
    assert artifacts["A0"]["path"] == str(target)
    assert artifacts["A0"]["sha256"] == capture.sha(target.read_bytes())
    assert artifacts["A0"]["recovered_invalid_cache"] is True

    archived = list(folder.glob("a0.response.invalid-cache-*"))
    assert len(archived) == 1
    assert archived[0].read_bytes() == b"<html>temporary block</html>"
    assert archived[0].name.endswith(
        capture.sha(b"<html>temporary block</html>")[:16]
    )


def test_acquire_symbol_retries_empty_and_html_chart_payloads(tmp_path, monkeypatch):
    from scripts.research.adjustment.acquisition import capture_pilot_snapshot as capture

    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    attempts = {"A0": 0, "A1": 0}

    def fake_request(url, timeout, retries, pace):
        if "t=ph&a=0" in url:
            attempts["A0"] += 1
            return b"" if attempts["A0"] == 1 else b"20261227,100,90,95,98,1,97;"
        if "t=ph&a=1" in url:
            attempts["A1"] += 1
            return (
                b"<html>temporary challenge</html>"
                if attempts["A1"] == 1
                else b"20261227,100,90,95,98,1,97;"
            )
        if "GetClosingPriceDailyList" in url:
            return b'{"closingPriceDaily":[]}'
        if "GetPriceAdjustList" in url:
            return b'{"priceAdjust":[]}'
        if "GetInstrumentShareChange" in url:
            return b'{"instrumentShareChange":[]}'
        if "GetInstrumentIdentity" in url:
            return b'{"instrumentIdentity":{"instrumentID":"IRO1TEST0001","cIsin":"IRO1TEST0001","subSector":{"cSoSecVal":1234}}}'
        if "GetInstrumentInfo" in url:
            return b'{"instrumentInfo":{"insCode":"123"}}'
        if "GetPreparedDataByInsCode" in url:
            return b'{"preparedData":[]}'
        raise AssertionError(url)

    monkeypatch.setattr(capture, "request", fake_request)
    monkeypatch.setattr(capture.time, "sleep", lambda _: None)

    bodies, _, errors, warnings, artifacts = capture.acquire_symbol(
        candidate, tmp_path, timeout=1, retries=1, pace=0
    )

    assert attempts == {"A0": 2, "A1": 2}
    assert bodies["A0"][0]["volume"] == 1
    assert bodies["A1"][0]["volume"] == 1
    assert errors == []
    assert warnings == []
    assert artifacts["A0"]["request_attempts"] == 2
    assert artifacts["A1"]["request_attempts"] == 2

    folder = tmp_path / candidate["slug"]
    assert (folder / "a0.response").read_bytes().startswith(b"20261227")
    assert (folder / "a1.response").read_bytes().startswith(b"20261227")
    failed_a0 = list(folder.glob("a0.response.failed-*"))
    failed_a1 = list(folder.glob("a1.response.failed-*"))
    assert len(failed_a0) == 1 and failed_a0[0].read_bytes() == b""
    assert len(failed_a1) == 1
    assert failed_a1[0].read_bytes() == b"<html>temporary challenge</html>"


def test_acquire_symbol_keeps_chart_blocked_after_content_retries_exhausted(
    tmp_path, monkeypatch
):
    from scripts.research.adjustment.acquisition import capture_pilot_snapshot as capture

    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }

    def fake_request(url, timeout, retries, pace):
        if "t=ph&a=0" in url:
            return b""
        if "t=ph&a=1" in url:
            return b"20261227,100,90,95,98,1,97;"
        if "GetClosingPriceDailyList" in url:
            return b'{"closingPriceDaily":[]}'
        if "GetPriceAdjustList" in url:
            return b'{"priceAdjust":[]}'
        if "GetInstrumentShareChange" in url:
            return b'{"instrumentShareChange":[]}'
        if "GetInstrumentIdentity" in url:
            return b'{"instrumentIdentity":{"instrumentID":"IRO1TEST0001","cIsin":"IRO1TEST0001","subSector":{"cSoSecVal":1234}}}'
        if "GetInstrumentInfo" in url:
            return b'{"instrumentInfo":{"insCode":"123"}}'
        if "GetPreparedDataByInsCode" in url:
            return b'{"preparedData":[]}'
        raise AssertionError(url)

    monkeypatch.setattr(capture, "request", fake_request)
    monkeypatch.setattr(capture.time, "sleep", lambda _: None)

    bodies, _, errors, _, artifacts = capture.acquire_symbol(
        candidate, tmp_path, timeout=1, retries=1, pace=0
    )

    assert "A0" not in bodies
    assert any(
        "A0 failed after 2 content/transport attempts" in error
        and "attempt 2/2" in error
        for error in errors
    )
    assert "A1" in bodies
    assert "A0" not in artifacts
    folder = tmp_path / candidate["slug"]
    assert not (folder / "a0.response").exists()
    failed_a0 = list(folder.glob("a0.response.failed-*"))
    assert len(failed_a0) == 1 and failed_a0[0].read_bytes() == b""


def test_identity_instrument_id_mismatch_is_rejected_even_when_info_ins_code_matches():
    candidate = {
        "symbol": "آباد", "slug": "ins-59612098290740355",
        "ins_code": "59612098290740355", "isin": "IRO1ABAD0001",
        "company_name": "توريستي ورفاهي آبادگران ايران", "sector_code": "5510",
    }
    a0 = [{"date": date(2026, 12, 27), "volume": 1, "close": 10}]

    with pytest.raises(CaptureError, match="instrumentID mismatch"):
        derive_row(candidate, {
            "A0": a0, "A1": a0, "DAILY": [], "PA": [], "SC": [],
            "IDENTITY": {
                "instrumentID": "IRO1ABAD0002",
                "cIsin": "IRO1ABAD0002",
                "subSector": {"cSoSecVal": 5510},
            },
            "INFO": {"insCode": "59612098290740355", "zTitad": 1000},
        }, date(2026, 12, 27))




def test_cisin_difference_is_retained_when_instrument_id_matches_catalog():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    a0 = [{"date": date(2026, 12, 27), "volume": 1, "close": 10}]

    row = derive_row(candidate, {
        "A0": a0, "A1": a0, "DAILY": [], "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001",
            "cIsin": "IRO1TEST0002",
            "subSector": {"cSoSecVal": 1234},
        },
        "INFO": {"insCode": "123", "zTitad": 1000},
    }, date(2026, 12, 27))

    assert row["_identity_verified"] is True
    assert row["_identity_endpoint_instrument_id"] == "IRO1TEST0001"
    assert row["_identity_isin_reported"] == "IRO1TEST0002"
    assert row["_identity_isin_matches_catalog"] is False


def test_identity_instrument_id_is_isin_not_numeric_ins_code():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    a0 = [{"date": date(2026, 12, 27), "volume": 1, "close": 10}]
    row = derive_row(candidate, {
        "A0": a0, "A1": a0, "DAILY": [], "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001", "cIsin": "IRO1TEST0001",
            "insCode": "0", "subSector": {"cSoSecVal": 1234},
        },
        "INFO": {"insCode": "123", "zTitad": 1000},
    }, date(2026, 12, 27))
    assert row["_identity_verified"] is True
    assert row["_identity_endpoint_instrument_id"] == "IRO1TEST0001"


def test_live_sector_mismatch_is_rejected():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123", "isin": "IRO1TEST0001",
        "company_name": "Test", "sector_code": "1234",
    }
    bodies = {
        "A0": [{"date": date(2026, 12, 27), "volume": 1, "close": 10}],
        "A1": [{"date": date(2026, 12, 27), "volume": 1, "close": 10}],
        "DAILY": [], "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001",
            "cIsin": "IRO1TEST0001", "subSector": {"cSoSecVal": 9999},
        },
        "INFO": {"insCode": "123", "zTitad": 1000},
    }
    with pytest.raises(CaptureError, match="sector code differs"):
        derive_row(candidate, bodies, date(2026, 12, 27))


def test_live_subsector_integer_is_zero_padded_and_sector_group_is_not_compared():
    candidate = {
        "symbol": "سيمرغ", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "0122",
    }
    a0 = [{"date": date(2026, 12, 27), "volume": 1, "close": 10}]
    row = derive_row(candidate, {
        "A0": a0, "A1": a0, "DAILY": [], "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001",
            "cIsin": "IRO1TEST0001",
            "sector": {"cSecVal": "01 "},
            "subSector": {"cSoSecVal": 122},
        },
        "INFO": {"insCode": "123", "zTitad": 1000,
                 "sector": {"cSecVal": "01 "}},
    }, date(2026, 12, 27))
    assert row["sector_code"] == "0122"


def test_live_nested_subsector_matches_catalog_sector_code():
    candidate = {
        "symbol": "فولاد", "slug": "ins-46348559193224090",
        "ins_code": "46348559193224090", "isin": "IRO1FOLD0009",
        "company_name": "فولاد مبارکه اصفهان", "sector_code": "2710",
    }
    a0 = [{"date": date(2026, 12, 27), "volume": 100, "close": 1000}]
    row = derive_row(candidate, {
        "A0": a0, "A1": a0, "DAILY": [], "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1FOLD0009",
            "insCode": "46348559193224090", "cIsin": "IRO1FOLD0009",
            "sector": {"cSecVal": "27 "},
            "subSector": {"cSoSecVal": 2710},
        },
        "INFO": {"insCode": "46348559193224090", "zTitad": 800000000000},
    }, date(2026, 12, 27))
    assert row["sector_code"] == "2710"
    assert row["market_cap"] == 800000000000000


def test_partial_capture_is_eligible_only_at_minimum_verified_row_count():
    assert selection_eligible(60, 60) is True
    assert selection_eligible(59, 60) is False
    assert selection_eligible(645, 60) is True


def test_partial_capture_threshold_cannot_be_lowered_below_pilot_size():
    with pytest.raises(ValueError, match="at least 60"):
        selection_eligible(59, 59)


def test_missing_a0_is_classified_inactive_only_with_complete_zero_activity_evidence():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    row = derive_row(candidate, {
        "DAILY": [
            {"insCode": "123", "dEven": 14051208, "qTotTran5J": 0, "qTotCap": 0,
             "zTotTran": 0, "pClosing": 100, "pDrCotVal": 100},
            {"insCode": "123", "dEven": 14051007, "qTotTran5J": 0, "qTotCap": 0,
             "zTotTran": 0, "pClosing": 99, "pDrCotVal": 0},
        ],
        "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001",
            "cIsin": "IRO1TEST0001",
            "subSector": {"cSoSecVal": 1234},
        },
        "INFO": {
            "insCode": "123", "lastDate": 0, "qTotTran5JAvg": 0,
        },
    }, date(2026, 12, 29))
    assert row["instrument_status"] == "I"
    assert row["last_trade_date"] == ""
    assert row["_inactivity_evidence"] == (
        "DAILY_ZERO_ACTIVITY_AND_INFO_ZERO_LASTDATE_AVGVOLUME"
    )


def test_missing_a0_accepts_placeholder_prices_when_identity_and_activity_prove_inactivity():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    row = derive_row(candidate, {
        "DAILY": [{
            "insCode": "123", "dEven": 20261230,
            "qTotTran5J": 0, "qTotCap": 0, "zTotTran": 0,
            "pClosing": 1000, "pDrCotVal": 1,
        }],
        "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001",
            "subSector": {"cSoSecVal": 1234},
        },
        "INFO": {
            "insCode": "123", "lastDate": 0, "qTotTran5JAvg": 0,
        },
    }, date(2026, 12, 30))
    assert row["instrument_status"] == "I"
    assert row["avg_daily_turnover_20d"] == ""
    assert row["last_trade_date"] == ""


def test_missing_a0_with_daily_rows_for_another_instrument_remains_blocked():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    with pytest.raises(CaptureError, match="A0 history missing"):
        derive_row(candidate, {
            "DAILY": [{
                "insCode": "999", "dEven": 20261230,
                "qTotTran5J": 0, "qTotCap": 0, "zTotTran": 0,
                "pClosing": 1000, "pDrCotVal": 1000,
            }],
            "PA": [], "SC": [],
            "IDENTITY": {
                "instrumentID": "IRO1TEST0001",
                "subSector": {"cSoSecVal": 1234},
            },
            "INFO": {
                "insCode": "123", "lastDate": 0, "qTotTran5JAvg": 0,
            },
        }, date(2026, 12, 30))


def test_missing_a0_with_empty_daily_remains_blocked():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    with pytest.raises(CaptureError, match="A0 history missing"):
        derive_row(candidate, {
            "DAILY": [], "PA": [], "SC": [],
            "IDENTITY": {
                "instrumentID": "IRO1TEST0001",
                "cIsin": "IRO1TEST0001",
                "subSector": {"cSoSecVal": 1234},
            },
            "INFO": {
                "insCode": "123", "lastDate": 0, "qTotTran5JAvg": 0,
            },
        }, date(2026, 12, 29))


def test_missing_a0_with_any_daily_activity_remains_blocked():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    with pytest.raises(CaptureError, match="A0 history missing"):
        derive_row(candidate, {
            "DAILY": [{
                "insCode": "123", "dEven": 14051208, "qTotTran5J": 1, "qTotCap": 100,
                "zTotTran": 1, "pClosing": 100, "pDrCotVal": 100,
            }],
            "PA": [], "SC": [],
            "IDENTITY": {
                "instrumentID": "IRO1TEST0001",
                "cIsin": "IRO1TEST0001",
                "subSector": {"cSoSecVal": 1234},
            },
            "INFO": {
                "insCode": "123", "lastDate": 0, "qTotTran5JAvg": 0,
            },
        }, date(2026, 12, 29))


@pytest.mark.parametrize(
    "identity, expected_error",
    [
        (
            {
                "instrumentID": "IRO1OTHER0001",
                "cIsin": "IRO1TEST0001",
                "subSector": {"cSoSecVal": 1234},
            },
            "instrumentID mismatch",
        ),
        (
            {
                "instrumentID": "IRO1TEST0001",
                "cIsin": "IRO1TEST0001",
                "subSector": {"cSoSecVal": 9999},
            },
            "sub-sector code differs",
        ),
    ],
)
def test_missing_a0_cannot_bypass_identity_or_sector_verification(
    identity, expected_error
):
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }

    with pytest.raises(CaptureError, match=expected_error):
        derive_row(candidate, {
            "DAILY": [
                {
                    "insCode": "123", "dEven": 14051208, "qTotTran5J": 0, "qTotCap": 0,
                    "zTotTran": 0, "pClosing": 100, "pDrCotVal": 100,
                },
            ],
            "PA": [], "SC": [],
            "IDENTITY": identity,
            "INFO": {
                "insCode": "123", "lastDate": 0, "qTotTran5JAvg": 0,
            },
        }, date(2026, 12, 29))


def test_artifact_hash_validation_accepts_unchanged_source():
    validate_artifact_hashes(
        {"A0": {"sha256": "same"}},
        {"A0": {"sha256": "same", "recovered_invalid_cache": False}},
    )


def test_artifact_hash_validation_rejects_unapproved_change():
    with pytest.raises(CaptureError, match="cached raw source hash changed for A0"):
        validate_artifact_hashes(
            {"A0": {"sha256": "old"}},
            {"A0": {"sha256": "new", "recovered_invalid_cache": False}},
        )


def test_artifact_hash_validation_accepts_explicit_invalid_cache_recovery():
    validate_artifact_hashes(
        {"A0": {"sha256": "old"}},
        {"A0": {"sha256": "new", "recovered_invalid_cache": True}},
    )


def test_main_preserves_previous_manifest_hash_and_blocks_changed_source(
    tmp_path, monkeypatch
):
    import json
    import sys

    from scripts.research.adjustment.acquisition import capture_pilot_snapshot as capture

    candidate = {
        "symbol": "TEST",
        "slug": "ins-123",
        "ins_code": "123",
        "isin": "IRO1TEST0001",
        "company_name": "Test",
        "sector_code": "1234",
    }

    catalog = tmp_path / "catalog.csv"
    catalog.write_text("test catalog", encoding="utf-8")
    output = tmp_path / "capture"
    output.mkdir()
    manifest_path = output / "capture_manifest.json"

    old_artifact = {
        "A0": {
            "path": str(output / "raw" / "ins-123" / "a0.response"),
            "bytes": 10,
            "sha256": "old-sha256",
            "url": "https://example.invalid/a0",
            "recovered_invalid_cache": False,
        }
    }

    previous_manifest = {
        "schema": "marketsage.pilot.snapshot.capture.v1",
        "as_of_date": "2026-12-30",
        "catalog_sha256": capture.sha(catalog.read_bytes()),
        "candidate_count": 1,
        "completed": ["ins-123"],
        "inactive": ["ins-123"],
        "blocked": {},
        "warnings": {},
        "raw_sources": {"ins-123": old_artifact},
        "classifications": {
            "ins-123": {"status": "inactive", "instrument_status": "I"}
        },
        "production_approved": False,
    }
    manifest_path.write_text(
        json.dumps(previous_manifest), encoding="utf-8"
    )

    monkeypatch.setattr(capture, "load_catalog", lambda _: [candidate])
    monkeypatch.setattr(
        capture, "request",
        lambda *args, **kwargs: b"20261230;20261230",
    )
    monkeypatch.setattr(
        capture, "acquire_symbol",
        lambda *args, **kwargs: (
            {"A0": []}, ["A0"], [], [],
            {
                "A0": {
                    **old_artifact["A0"],
                    "sha256": "new-sha256",
                    "recovered_invalid_cache": False,
                }
            },
        ),
    )
    monkeypatch.setattr(
        sys, "argv",
        [
            "capture_pilot_snapshot.py",
            "--catalog", str(catalog),
            "--output-dir", str(output),
        ],
    )

    result = capture.main()

    saved = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert result == 2
    assert saved["completed"] == []
    assert saved["inactive"] == []
    assert "ins-123" in saved["blocked"]
    assert saved["classifications"]["ins-123"]["status"] == "blocked"
    assert saved["raw_sources"]["ins-123"]["A0"]["sha256"] == "old-sha256"
    assert any(
        "cached raw source hash changed for A0" in reason
        for reason in saved["blocked"]["ins-123"]
    )


def test_manifest_classification_removes_stale_completed_and_inactive_when_blocked():
    manifest = {
        "completed": ["ins-123"],
        "inactive": ["ins-123"],
        "blocked": {},
    }

    record_manifest_classification(
        manifest, "ins-123", "blocked", {"reason": ["CaptureError: unavailable"]}
    )

    assert manifest["completed"] == []
    assert manifest["inactive"] == []
    assert manifest["blocked"]["ins-123"] == ["CaptureError: unavailable"]
    assert manifest["classifications"]["ins-123"]["status"] == "blocked"


def test_manifest_classification_transitions_blocked_to_inactive_and_active():
    manifest = {
        "completed": [],
        "inactive": [],
        "blocked": {"ins-123": ["old failure"]},
    }

    record_manifest_classification(
        manifest, "ins-123", "inactive",
        {"_identity_verified": True, "_inactivity_evidence": "daily-zero"},
    )
    assert manifest["completed"] == ["ins-123"]
    assert manifest["inactive"] == ["ins-123"]
    assert "ins-123" not in manifest["blocked"]
    assert manifest["classifications"]["ins-123"]["_inactivity_evidence"] == "daily-zero"

    record_manifest_classification(
        manifest, "ins-123", "active", {"_identity_verified": True}
    )
    assert manifest["completed"] == ["ins-123"]
    assert manifest["inactive"] == []
    assert "ins-123" not in manifest["blocked"]
    assert manifest["classifications"]["ins-123"]["status"] == "active"


@pytest.mark.parametrize(
    "raw_date, expected",
    [
        (20261229, date(2026, 12, 29)),
        ("20200704", date(2020, 7, 4)),
        (14051208, jalali_to_gregorian(1405, 12, 8)),
    ],
)
def test_parse_tsetmc_daily_date_supports_both_observed_calendars(raw_date, expected):
    assert parse_tsetmc_daily_date(raw_date) == expected


@pytest.mark.parametrize(
    "daily_date, expected_turnover",
    [
        (20261228, 1200.0),
        (14051007, 800.0),
    ],
)
def test_derive_row_matches_daily_turnover_for_gregorian_and_jalali_dates(
    daily_date, expected_turnover
):
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    trade_date = (
        date(2026, 12, 28)
        if daily_date == 20261228
        else jalali_to_gregorian(1405, 10, 7)
    )
    chart = [
        {"date": trade_date, "volume": 10, "close": 100},
        {"date": date(2026, 12, 29), "volume": 20, "close": 110},
    ]
    row = derive_row(candidate, {
        "A0": chart,
        "A1": chart,
        "DAILY": [
            {"dEven": daily_date, "qTotCap": expected_turnover},
            {"dEven": 20261229, "qTotCap": 1600.0},
        ],
        "PA": [], "SC": [],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001",
            "cIsin": "IRO1TEST0001",
            "subSector": {"cSoSecVal": 1234},
        },
        "INFO": {"insCode": "123", "zTitad": 1000},
    }, date(2026, 12, 29))

    assert row["avg_daily_turnover_20d"] == (expected_turnover + 1600.0) / 2
    assert row["data_gap_days"] == 18


def test_offline_acquisition_reads_verified_raw_files_without_network_or_mutation(
    tmp_path, monkeypatch
):
    from scripts.research.adjustment.acquisition import capture_pilot_snapshot as capture

    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    folder = tmp_path / candidate["slug"]
    folder.mkdir()
    payloads = {
        "a0.response": b"20261229,100,90,95,98,1,97;",
        "a1.response": b"20261229,100,90,95,98,1,97;",
        "daily.response": b'{"closingPriceDaily":[]}',
        "pa.response": b'{"priceAdjust":[]}',
        "sc.response": b'{"instrumentShareChange":[]}',
        "identity.response": (
            b'{"instrumentIdentity":{"instrumentID":"IRO1TEST0001",'
            b'"cIsin":"IRO1TEST0001","subSector":{"cSoSecVal":1234}}}'
        ),
        "info.response": b'{"instrumentInfo":{"insCode":"123","zTitad":1000}}',
        "codal.response": b'{"preparedData":[]}',
    }
    expected = {}
    original_hashes = {}
    for filename, raw in payloads.items():
        path = folder / filename
        path.write_bytes(raw)
        original_hashes[filename] = capture.sha(raw)
        name = filename.split(".", 1)[0].upper()
        expected[name] = {
            "sha256": capture.sha(raw),
            "url": f"https://example.invalid/{name.lower()}",
        }

    def forbidden_request(*args, **kwargs):
        raise AssertionError("offline rebuild attempted a network request")

    monkeypatch.setattr(capture, "request", forbidden_request)
    bodies, coverage, errors, warnings, artifacts = capture.acquire_symbol_offline(
        candidate, tmp_path, expected
    )

    assert errors == []
    assert warnings == []
    assert bodies["A0"][0]["volume"] == 1
    assert "IDENTITY" in bodies and "INFO" in bodies
    assert artifacts["A0"]["offline_source"] is True
    assert artifacts["A0"]["sha256"] == original_hashes["a0.response"]
    assert {
        path.name: capture.sha(path.read_bytes())
        for path in folder.iterdir()
    } == original_hashes


def test_offline_acquisition_blocks_hash_mismatch_without_repairing_raw_file(
    tmp_path, monkeypatch
):
    from scripts.research.adjustment.acquisition import capture_pilot_snapshot as capture

    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    folder = tmp_path / candidate["slug"]
    folder.mkdir()
    raw = b"<html>blocked</html>"
    target = folder / "a0.response"
    target.write_bytes(raw)

    monkeypatch.setattr(
        capture, "request",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("offline rebuild attempted a network request")
        ),
    )
    bodies, _, errors, _, artifacts = capture.acquire_symbol_offline(
        candidate, tmp_path, {"A0": {"sha256": "not-the-real-hash"}}
    )

    assert "A0" not in bodies
    assert any("raw response hash mismatch" in error for error in errors)
    assert artifacts == {}
    assert target.read_bytes() == raw
    assert sorted(path.name for path in folder.iterdir()) == ["a0.response"]


def test_offline_acquisition_missing_manifest_entry_is_blocked_not_fetched(
    tmp_path, monkeypatch
):
    from scripts.research.adjustment.acquisition import capture_pilot_snapshot as capture

    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    (tmp_path / candidate["slug"]).mkdir()
    monkeypatch.setattr(
        capture, "request",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("offline rebuild attempted a network request")
        ),
    )
    bodies, _, errors, _, _ = capture.acquire_symbol_offline(
        candidate, tmp_path, {}
    )

    assert bodies == {}
    assert any("absent from the acquisition manifest" in error for error in errors)




def test_market_fourth_without_a0_a1_history_gets_separate_classification():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    result = derive_row(candidate, {
        "DAILY": [], "PA": [], "SC": [],
        "CODAL": [{"letterCode": "some-codal-record"}],
        "IDENTITY": {
            "instrumentID": "IRO1TEST0001",
            "cIsin": "IRO1DIFFERENT",
            "subSector": {"cSoSecVal": 1234},
        },
        "INFO": {
            "insCode": "123",
            "lastDate": 0,
            "qTotTran5JAvg": 0,
            "cgrValCotTitle": "بازار چهارم بورس",
        },
    }, date(2026, 12, 29))

    assert result["_classification_status"] == "market_fourth_no_price_history"
    assert result["_market_group_field"] == "cgrValCotTitle"
    assert result["_market_group_title"] == "بازار چهارم بورس"
    assert result["_a0_a1_missing"] is True
    assert result["_identity_verified"] is True
    assert result["_codal_records_observed"] == 1
    assert "instrument_status" not in result


def test_market_fourth_classification_does_not_mark_symbol_completed_or_inactive():
    manifest = {
        "completed": ["ins-123"],
        "inactive": ["ins-123"],
        "blocked": {"ins-123": ["old blocker"]},
        "classifications": {},
    }

    record_manifest_classification(
        manifest,
        "ins-123",
        "market_fourth_no_price_history",
        {
            "_identity_verified": True,
            "_market_group_title": "بازار چهارم بورس",
        },
    )

    assert manifest["completed"] == []
    assert manifest["inactive"] == []
    assert manifest["blocked"] == {}
    assert manifest["market_fourth_no_price_history"] == ["ins-123"]
    assert manifest["classifications"]["ins-123"]["status"] == (
        "market_fourth_no_price_history"
    )


def test_non_fourth_market_with_missing_chart_history_remains_blocked():
    candidate = {
        "symbol": "TEST", "slug": "ins-123", "ins_code": "123",
        "isin": "IRO1TEST0001", "company_name": "Test", "sector_code": "1234",
    }
    with pytest.raises(CaptureError, match="A0 history missing"):
        derive_row(candidate, {
            "DAILY": [], "PA": [], "SC": [],
            "IDENTITY": {
                "instrumentID": "IRO1TEST0001",
                "subSector": {"cSoSecVal": 1234},
            },
            "INFO": {
                "insCode": "123",
                "lastDate": 0,
                "qTotTran5JAvg": 0,
                "cgrValCotTitle": "بازار سوم بورس",
            },
        }, date(2026, 12, 29))
