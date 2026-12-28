from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from typing import Any


def canonical_json(value: Any) -> str:
    """Stable JSON representation for fingerprints and hash chains."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_value(value: Any) -> str:
    return sha256_bytes(canonical_json(value).encode("utf-8"))


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalized_integer(value: Any, field: str) -> str:
    if value is None or isinstance(value, bool):
        raise ValueError(f"{field}: expected an integer-like value")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{field}: invalid numeric value {value!r}") from exc
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError(f"{field}: expected a finite integer, got {value!r}")
    return str(int(number))


def normalize_date(value: Any, field: str = "date") -> str:
    raw = str(value or "").strip()
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        raw = raw.replace("-", "")
    if len(raw) != 8 or not raw.isdigit():
        raise ValueError(f"{field}: expected YYYYMMDD or YYYY-MM-DD, got {value!r}")
    # Validate calendar date; TSETMC dates are Gregorian YYYYMMDD.
    from datetime import date
    try:
        date(int(raw[:4]), int(raw[4:6]), int(raw[6:8]))
    except ValueError as exc:
        raise ValueError(f"{field}: invalid Gregorian date {value!r}") from exc
    return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
