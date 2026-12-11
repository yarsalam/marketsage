from decimal import Decimal

import pytest

from tindex_normalizer import (
    TindexSchemaError,
    normalize_currency_rates,
)


def test_normalizes_record_without_guessing_unit():
    result = normalize_currency_rates({
        "success": True,
        "data": [{
            "key": "example",
            "name": "Example",
            "rate": 123.45,
            "decimals": 2,
        }],
    })

    assert len(result) == 1
    assert result[0]["raw_rate"] == Decimal("123.45")
    assert result[0]["provider_decimals"] == 2
    assert result[0]["unit"] is None
    assert result[0]["observed_at"] is None
    assert result[0]["eligible_for_scoring"] is False


@pytest.mark.parametrize("payload", [
    None,
    [],
    {"success": False, "data": []},
    {"success": True, "data": {}},
])
def test_rejects_invalid_envelope(payload):
    with pytest.raises(TindexSchemaError):
        normalize_currency_rates(payload)


@pytest.mark.parametrize("rate", [True, "123", float("nan"), float("inf"), -1])
def test_rejects_invalid_rate(rate):
    payload = {
        "success": True,
        "data": [{
            "key": "example",
            "name": "Example",
            "rate": rate,
            "decimals": 2,
        }],
    }

    with pytest.raises(TindexSchemaError):
        normalize_currency_rates(payload)


def test_rejects_negative_decimals():
    with pytest.raises(TindexSchemaError):
        normalize_currency_rates({
            "success": True,
            "data": [{
                "key": "example",
                "name": "Example",
                "rate": 10,
                "decimals": -1,
            }],
        })


def test_empty_data_is_valid():
    assert normalize_currency_rates({
        "success": True,
        "data": [],
    }) == []
