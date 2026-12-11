"""Conservative normalization for Tindex currency-rate responses.

No unit conversion or production-scoring eligibility is inferred.
"""
from decimal import Decimal, InvalidOperation
from typing import Any


class TindexSchemaError(ValueError):
    """Raised when a Tindex payload does not match the expected schema."""


def normalize_currency_rates(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise TindexSchemaError("Payload must be a JSON object.")

    if payload.get("success") is not True:
        raise TindexSchemaError("Tindex payload success must be true.")

    records = payload.get("data")
    if not isinstance(records, list):
        raise TindexSchemaError("Payload data must be a list.")

    normalized = []

    for index, record in enumerate(records):
        prefix = f"data[{index}]"

        if not isinstance(record, dict):
            raise TindexSchemaError(f"{prefix} must be an object.")

        key = record.get("key")
        name = record.get("name")
        rate = record.get("rate")
        decimals = record.get("decimals")

        if not isinstance(key, str) or not key.strip():
            raise TindexSchemaError(f"{prefix}.key must be a non-empty string.")

        if not isinstance(name, str) or not name.strip():
            raise TindexSchemaError(f"{prefix}.name must be a non-empty string.")

        if isinstance(rate, bool) or not isinstance(rate, (int, float, Decimal)):
            raise TindexSchemaError(f"{prefix}.rate must be numeric.")

        try:
            rate_decimal = Decimal(str(rate))
        except (InvalidOperation, ValueError):
            raise TindexSchemaError(f"{prefix}.rate is invalid.") from None

        if not rate_decimal.is_finite() or rate_decimal < 0:
            raise TindexSchemaError(
                f"{prefix}.rate must be finite and non-negative."
            )

        if isinstance(decimals, bool) or not isinstance(decimals, int):
            raise TindexSchemaError(f"{prefix}.decimals must be an integer.")

        if decimals < 0:
            raise TindexSchemaError(f"{prefix}.decimals must be non-negative.")

        normalized.append({
            "source_id": "iran.tindex.public_api",
            "instrument_key": key.strip(),
            "display_name": name.strip(),
            "raw_rate": rate_decimal,
            "provider_decimals": decimals,
            "unit": None,
            "observed_at": None,
            "retrieved_at": None,
            "eligible_for_scoring": False,
        })

    return normalized
