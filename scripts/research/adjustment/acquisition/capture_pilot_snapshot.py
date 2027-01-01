#!/usr/bin/env python3
"""Capture one resumable, evidence-preserving TSETMC/CODAL pilot snapshot.

This tool acquires raw responses and emits a metrics CSV for the fail-closed
pilot selector. It does not approve identity, reconcile legal events, or
calculate adjusted prices. Missing/unrecognized provider fields remain blank.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import gzip
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

CDN = "https://cdn.tsetmc.com/api"
MEMBERS = "https://members.tsetmc.com/tsev2/chart/data/Financial.aspx"
LAST_DAY = "https://service.tsetmc.com/tsev2/data/TseClient2.aspx?t=LastPossibleDeven"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Referer": "https://www.tsetmc.com/",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Encoding": "identity",
    "Connection": "close",
}
FIELDS = [
    "as_of_date", "symbol", "slug", "ins_code", "isin", "company_name",
    "sector_code", "avg_daily_turnover_20d", "market_cap",
    "trading_days_20d", "positive_volume_days_20d", "corporate_action_count",
    "corporate_action_types", "data_gap_days", "unresolved_event_count",
    "source_coverage", "last_trade_date", "instrument_status",
]


class CaptureError(RuntimeError):
    pass


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def validate_artifact_hashes(
    previous_artifacts: dict, current_artifacts: dict
) -> None:
    """Reject changed cached sources unless an invalid cache was reacquired."""
    for source_name, artifact in current_artifacts.items():
        previous = previous_artifacts.get(source_name)
        if (
            previous
            and previous.get("sha256") != artifact["sha256"]
            and not artifact.get("recovered_invalid_cache")
        ):
            raise CaptureError(
                f"cached raw source hash changed for {source_name}"
            )


def record_manifest_classification(
    manifest: dict, slug: str, status: str, evidence: dict | None = None
) -> None:
    """Keep terminal acquisition classifications mutually consistent."""
    supported = {
        "active", "inactive", "blocked", "market_fourth_no_price_history"
    }
    if status not in supported:
        raise ValueError(f"unsupported classification status: {status}")

    evidence = dict(evidence or {})
    completed = set(manifest.get("completed", []))
    inactive = set(manifest.get("inactive", []))
    market_fourth = set(manifest.get("market_fourth_no_price_history", []))
    blocked = manifest.setdefault("blocked", {})

    completed.discard(slug)
    inactive.discard(slug)
    market_fourth.discard(slug)
    blocked.pop(slug, None)

    if status == "blocked":
        blocked[slug] = evidence.get("reason", [])
    elif status == "market_fourth_no_price_history":
        market_fourth.add(slug)
    else:
        completed.add(slug)
        if status == "inactive":
            inactive.add(slug)

    manifest["completed"] = sorted(completed)
    manifest["inactive"] = sorted(inactive)
    manifest["market_fourth_no_price_history"] = sorted(market_fourth)
    manifest.setdefault("classifications", {})[slug] = {
        "status": status,
        **evidence,
    }


def jalali_to_gregorian(jy: int, jm: int, jd: int) -> date:
    jy += 1595
    days = -355668 + 365 * jy + (jy // 33) * 8 + ((jy % 33 + 3) // 4) + jd
    if jm < 7:
        days += (jm - 1) * 31
    else:
        days += 186 + (jm - 7) * 30
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        gy += 100 * ((days - 1) // 36524)
        days = (days - 1) % 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    gd = days + 1
    leap = gy % 4 == 0 and (gy % 100 != 0 or gy % 400 == 0)
    month_days = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    gm = 1
    while gm <= 12 and gd > month_days[gm - 1]:
        gd -= month_days[gm - 1]
        gm += 1
    return date(gy, gm, gd)


def parse_tsetmc_daily_date(raw_date) -> date:
    """Parse TSETMC DAILY.dEven in either observed Gregorian or Jalali form."""
    token = str(raw_date).strip()
    if not re.fullmatch(r"\d{1,8}", token):
        raise ValueError(f"invalid TSETMC daily date token: {raw_date!r}")
    token = token.zfill(8)
    year, month, day = int(token[:4]), int(token[4:6]), int(token[6:])
    if 1900 <= year <= 2100:
        return date(year, month, day)
    if 1300 <= year <= 1499:
        return jalali_to_gregorian(year, month, day)
    raise ValueError(f"unsupported TSETMC daily date year: {year}")


def parse_last_day(text: str) -> date:
    # LastPossibleDeven has been observed as a semicolon-delimited pair of
    # Gregorian dates (e.g. 20261229;20261229), while older responses use
    # Jalali dates. Normalize localized digits and support both calendars.
    translation = str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
        "01234567890123456789",
    )
    normalized = text.translate(translation)
    matches = re.findall(
        r"(?<!\d)((?:1[34]|19|20)\d{2})[./-]?([01]?\d)[./-]?([0-3]?\d)(?!\d)",
        normalized,
    )
    if not matches:
        preview = " ".join(normalized.split())[:240]
        raise CaptureError(
            "LastPossibleDeven did not contain a supported Jalali/Gregorian date; "
            f"response preview={preview!r}"
        )
    candidates = []
    for year, month, day in matches:
        try:
            y, m, d = int(year), int(month), int(day)
            if not 1 <= m <= 12 or not 1 <= d <= 31:
                continue
            if y >= 1900:
                candidates.append(date(y, m, d))
            else:
                candidates.append(jalali_to_gregorian(y, m, d))
        except (ValueError, OverflowError):
            continue
    if not candidates:
        raise CaptureError("LastPossibleDeven date tokens were invalid")
    return max(candidates)

def request(url: str, timeout: int, retries: int, pace: float) -> bytes:
    last = ""
    for attempt in range(retries + 1):
        try:
            req = Request(url, headers=HEADERS, method="GET")
            with urlopen(req, timeout=timeout) as response:
                status = int(getattr(response, "status", 200))
                body = response.read()
            if status != 200:
                raise CaptureError(f"HTTP {status}: {url}")
            if pace:
                time.sleep(pace)
            return body
        except HTTPError as exc:
            last = f"HTTP {exc.code}: {exc.reason}"
            if exc.code not in (429, 500, 502, 503, 504) or attempt >= retries:
                break
            retry = exc.headers.get("Retry-After") if exc.headers else None
            try:
                delay = min(60.0, float(retry)) if retry else min(15.0, 2 ** attempt)
            except ValueError:
                delay = min(15.0, 2 ** attempt)
            time.sleep(delay)
        except (URLError, TimeoutError, OSError) as exc:
            last = f"{type(exc).__name__}: {exc}"
            if attempt >= retries:
                break
            time.sleep(min(15.0, 2 ** attempt))
    raise CaptureError(f"request failed: {last}; {url}")


def unwrap_json(raw: bytes, key: str, expected: type):
    obj = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(obj, dict) or key not in obj or not isinstance(obj[key], expected):
        raise CaptureError(f"unexpected {key} response envelope")
    return obj[key]


def parse_chart(raw: bytes) -> list[dict]:
    # The members endpoint may return a gzip body even when the request asks
    # for identity encoding. Preserve the wire bytes in the raw artifact, but
    # transparently decompress for parsing.
    payload = raw
    if raw.startswith(bytes((0x1f, 0x8b))):
        try:
            payload = gzip.decompress(raw)
        except (OSError, EOFError) as exc:
            raise CaptureError(f"chart response has invalid gzip payload: {exc}") from exc
    try:
        text = payload.decode("utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        raise CaptureError(f"chart response is not UTF-8 after decompression: {exc}") from exc
    if not text or "<html" in text[:500].lower():
        raise CaptureError("chart response is empty or HTML")
    result = []
    for item in text.replace("\r", "").replace("\n", "").split(";"):
        if not item.strip():
            continue
        parts = [x.strip() for x in item.split(",")]
        if len(parts) != 7 or not re.fullmatch(r"\d{8}", parts[0]):
            raise CaptureError("unexpected A0/A1 chart row")
        d = datetime.strptime(parts[0], "%Y%m%d").date()
        vals = [int(x) for x in parts[1:]]
        result.append({"date": d, "high": vals[0], "low": vals[1], "open": vals[2],
                       "last": vals[3], "volume": vals[4], "close": vals[5]})
    dates = [x["date"] for x in result]
    if not result or dates != sorted(dates) or len(dates) != len(set(dates)):
        raise CaptureError("A0/A1 chart dates empty, duplicate or unordered")
    return result


def first_value(obj: dict, names: tuple[str, ...]):
    for name in names:
        value = obj.get(name)
        if value not in (None, ""):
            return value
    return None


def numeric(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if n >= 0 and n < float("inf") else None
    except (TypeError, ValueError):
        return None


def load_catalog(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"symbol", "slug", "ins_code", "isin", "company_name", "sector_code"}
        if not reader.fieldnames or not required.issubset(reader.fieldnames):
            raise CaptureError(f"candidate catalog missing columns: {sorted(required - set(reader.fieldnames or []))}")
        rows = list(reader)
    if not rows:
        raise CaptureError("candidate catalog is empty")
    codes = [x["ins_code"] for x in rows]
    if len(codes) != len(set(codes)):
        raise CaptureError("candidate catalog contains duplicate ins_code")
    return rows


def endpoint_urls(code: str, symbol: str) -> dict[str, str]:
    from urllib.parse import quote
    return {
        "A0": f"{MEMBERS}?i={code}&t=ph&a=0",
        "A1": f"{MEMBERS}?i={code}&t=ph&a=1",
        "DAILY": f"{CDN}/ClosingPrice/GetClosingPriceDailyList/{code}/0",
        "PA": f"{CDN}/ClosingPrice/GetPriceAdjustList/{code}",
        "SC": f"{CDN}/Instrument/GetInstrumentShareChange/{code}",
        "IDENTITY": f"{CDN}/Instrument/GetInstrumentIdentity/{code}",
        "INFO": f"{CDN}/Instrument/GetInstrumentInfo/{code}",
        "CODAL": f"{CDN}/Codal/GetPreparedDataByInsCode/100/{code}",
    }


def parse_source_response(name: str, raw: bytes, expected: dict):
    if name in ("A0", "A1"):
        return parse_chart(raw)
    key, typ = expected[name]
    return unwrap_json(raw, key, typ)


def request_valid_chart(
    url: str, name: str, target: Path, timeout: int, retries: int, pace: float
) -> tuple[bytes, list[dict], int]:
    """Fetch and parse a chart response, retrying invalid HTTP-200 payloads.

    Rejected wire responses are retained as immutable .failed-* artifacts.
    The canonical response path is only written by acquire_symbol after
    successful parsing, so an invalid response can never replace valid data.
    """
    failures = []
    for attempt in range(retries + 1):
        raw = None
        try:
            # request() owns transport errors; this outer loop also retries
            # successful HTTP responses whose content fails chart validation.
            raw = request(url, timeout, retries=0, pace=pace)
            parsed = parse_chart(raw)
            return raw, parsed, attempt + 1
        except Exception as exc:
            artifact_note = "no response body"
            if raw is not None:
                failed = target.with_name(
                    target.name + f".failed-{sha(raw)[:16]}"
                )
                if not failed.exists():
                    failed.write_bytes(raw)
                artifact_note = (
                    f"bytes={len(raw)}, sha256={sha(raw)}, "
                    f"preserved={failed.name}"
                )
            failures.append(
                f"attempt {attempt + 1}/{retries + 1}: "
                f"{type(exc).__name__}: {exc} ({artifact_note})"
            )
            if attempt >= retries:
                break
            time.sleep(min(15.0, 2 ** attempt))

    raise CaptureError(
        f"{name} failed after {len(failures)} content/transport attempts: "
        + " | ".join(failures)
    )


def preserve_invalid_cache(target: Path, raw: bytes) -> Path:
    """Keep a rejected cached response as immutable evidence before refetching."""
    digest = sha(raw)[:16]
    archive = target.with_name(target.name + f".invalid-cache-{digest}")
    if not archive.exists():
        archive.write_bytes(raw)
    return archive


def persist_last_day_evidence(path: Path, current_raw: bytes, as_of: date) -> dict:
    """Preserve the first valid LastPossibleDeven response for a capture."""
    if path.exists():
        stored_raw = path.read_bytes()
        stored_as_of = parse_last_day(
            stored_raw.decode("utf-8-sig", errors="replace")
        )
        if stored_as_of != as_of:
            raise CaptureError(
                "stored LastPossibleDeven response does not match the current market date"
            )
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(current_raw)
        tmp.replace(path)

    stored_raw = path.read_bytes()
    return {
        "path": str(path), "bytes": len(stored_raw), "sha256": sha(stored_raw)
    }


def acquire_symbol(row: dict, raw_root: Path, timeout: int, retries: int, pace: float):
    code = row["ins_code"]
    folder = raw_root / row["slug"]
    folder.mkdir(parents=True, exist_ok=True)
    bodies, coverage, errors, warnings, artifacts = {}, [], [], [], {}
    expected = {
        "A0": None, "A1": None, "DAILY": ("closingPriceDaily", list),
        "PA": ("priceAdjust", list), "SC": ("instrumentShareChange", list),
        "IDENTITY": ("instrumentIdentity", dict), "INFO": ("instrumentInfo", dict),
        "CODAL": ("preparedData", list),
    }
    for name, url in endpoint_urls(code, row["symbol"]).items():
        target = folder / f"{name.lower()}.response"
        recovered_invalid_cache = False
        request_attempts = 0
        try:
            raw = target.read_bytes() if target.exists() else None
            if raw is not None:
                try:
                    parsed = parse_source_response(name, raw, expected)
                except Exception:
                    # A previous interrupted/blocked request may have left an
                    # empty or HTML cache. Preserve it, then reacquire this
                    # source instead of treating cache existence as success.
                    preserve_invalid_cache(target, raw)
                    recovered_invalid_cache = True
                    raw = None
            if raw is None:
                if name in {"A0", "A1"}:
                    fresh, parsed, request_attempts = request_valid_chart(
                        url, name, target, timeout, retries, pace
                    )
                else:
                    fresh = request(url, timeout, retries, pace)
                    request_attempts = 1
                    parsed = parse_source_response(name, fresh, expected)
                tmp = target.with_suffix(target.suffix + ".tmp")
                tmp.write_bytes(fresh)
                tmp.replace(target)
                raw = fresh
            artifacts[name] = {
                "path": str(target), "bytes": len(raw), "sha256": sha(raw), "url": url,
                "recovered_invalid_cache": recovered_invalid_cache,
                "request_attempts": request_attempts,
            }
            bodies[name] = parsed
            coverage.append(name if name in {"A0", "A1", "DAILY", "PA", "SC"} else
                            "CODAL" if name == "CODAL" else None)
        except Exception as exc:
            message = f"{name}: {type(exc).__name__}: {exc}"
            (errors if name in {"A0", "IDENTITY", "INFO"} else warnings).append(message)
    return bodies, sorted({x for x in coverage if x}), errors, warnings, artifacts


def derive_row(candidate: dict, bodies: dict, as_of: date) -> dict:
    required = {"IDENTITY", "INFO"}
    missing = sorted(required - set(bodies))
    if missing:
        raise CaptureError(f"required source responses missing: {missing}")
    a0 = bodies.get("A0") or []
    a1 = bodies.get("A1") or []
    daily = bodies.get("DAILY") or []
    pa = bodies.get("PA") or []
    sc = bodies.get("SC") or []
    identity = bodies.get("IDENTITY") or {}
    info = bodies.get("INFO") or {}
    codal = bodies.get("CODAL") or []

    # A missing A0 can establish inactivity only when independent TSETMC
    # evidence is complete and internally consistent: DAILY has observations,
    # every row identifies this instrument, all three activity fields are
    # present and zero, and INFO independently reports no last date / average
    # volume. DAILY price fields are deliberately not used as proof of trading:
    # TSETMC may return placeholder/carry-forward prices for zero-activity rows.
    # Otherwise A0 remains a hard blocker.
    # Identity and sector must be explicitly verified before a symbol enters the snapshot.
    provider_isin = first_value(identity, ("cIsin", "cisin", "ISIN"))
    provider_instrument_id = first_value(identity, ("instrumentID", "instrumentId"))
    provider_code = first_value(info, ("insCode", "inscode", "InsCode"))
    identity_subsector = identity.get("subSector") if isinstance(identity.get("subSector"), dict) else {}
    info_subsector = info.get("subSector") if isinstance(info.get("subSector"), dict) else {}
    # Candidate catalog sector_code is the four-digit TSETMC sub-sector code.
    # Compare only cSoSecVal/subSectorCode; sector.cSecVal is the broader
    # two-digit sector group and must never be used as a fallback.
    provider_sector_raw = (
        first_value(identity_subsector, ("cSoSecVal", "csosecval", "subSectorCode"))
        or first_value(info_subsector, ("cSoSecVal", "csosecval", "subSectorCode"))
    )
    provider_sector = (
        str(provider_sector_raw).strip().zfill(4)
        if provider_sector_raw is not None and str(provider_sector_raw).strip().isdigit()
        else None
    )
    catalog_sector_raw = str(candidate["sector_code"]).strip()
    catalog_sector = (
        catalog_sector_raw.zfill(4) if catalog_sector_raw.isdigit()
        else catalog_sector_raw
    )
    # Observed TSETMC contract:
    # - GetInstrumentInfo.insCode must match the catalog numeric ins_code.
    # - GetInstrumentIdentity.instrumentID must match the catalog ISIN.
    # - cIsin is retained as reported evidence, but may differ from catalog ISIN.
    # Never compare instrumentID with the numeric catalog ins_code.
    if provider_code and str(provider_code).strip() != candidate["ins_code"]:
        raise CaptureError(
            "TSETMC identity insCode mismatch: "
            f"catalog={candidate['ins_code']!r}, provider={str(provider_code).strip()!r}"
        )
    if not provider_code or not provider_instrument_id:
        raise CaptureError("TSETMC identity/info responses lack explicit instrument identity verification")
    if str(provider_instrument_id).strip() != candidate["isin"]:
        raise CaptureError(
            "TSETMC instrumentID mismatch: "
            f"catalog={candidate['isin']!r}, "
            f"provider={str(provider_instrument_id).strip()!r}"
        )

    if not provider_sector:
        raise CaptureError("TSETMC identity/info responses lack a verifiable sector code")
    if provider_sector != catalog_sector:
        raise CaptureError(
            "TSETMC sub-sector code differs from candidate catalog: "
            f"catalog={catalog_sector!r}, provider={provider_sector!r}, "
            f"raw_provider={provider_sector_raw!r}"
        )
    if not a0:
        market_group_title = str(
            first_value(info, ("cgrValCotTitle", "cgrvalcottitle")) or ""
        ).strip()
        if not a1 and market_group_title == "بازار چهارم بورس":
            # A market-group/access classification, not proof of delisting or
            # permanent inactivity. Keep it out of metrics and inactive rows.
            return {
                "_classification_status": "market_fourth_no_price_history",
                "_market_group_field": "cgrValCotTitle",
                "_market_group_title": market_group_title,
                "_a0_a1_missing": True,
                "_identity_verified": True,
                "_identity_isin_reported": str(provider_isin or ""),
                "_identity_isin_matches_catalog": bool(
                    provider_isin
                    and str(provider_isin).strip() == candidate["isin"]
                ),
                "_identity_endpoint_instrument_id": str(provider_instrument_id),
                "_codal_records_observed": len(codal),
            }

        activity_fields = ("qTotTran5J", "qTotCap", "zTotTran")
        expected_code = str(candidate["ins_code"]).strip()
        daily_is_proven_inactive = bool(daily)
        for item in daily:
            row_code = first_value(item, ("insCode", "inscode", "InsCode"))
            activity = [numeric(item.get(key)) for key in activity_fields]
            if (
                row_code is None
                or str(row_code).strip() != expected_code
                or any(value is None or value != 0 for value in activity)
            ):
                daily_is_proven_inactive = False
                break
        last_date = numeric(first_value(info, ("lastDate", "lastdate", "LastDate")))
        avg_volume = numeric(first_value(info, ("qTotTran5JAvg", "qtottran5javg")))
        if daily_is_proven_inactive and last_date == 0 and avg_volume == 0:
            return {
                "as_of_date": as_of.isoformat(), "symbol": candidate["symbol"],
                "slug": candidate["slug"], "ins_code": candidate["ins_code"],
                "isin": candidate["isin"], "company_name": candidate["company_name"],
                "sector_code": candidate["sector_code"],
                "avg_daily_turnover_20d": "", "market_cap": "",
                "trading_days_20d": 0, "positive_volume_days_20d": 0,
                "corporate_action_count": len(pa) + len(sc) if "PA" in bodies and "SC" in bodies else "",
                "corporate_action_types": "|".join(
                    name for name, values in (("PA", pa), ("SC", sc))
                    if name in bodies and values
                ),
                "data_gap_days": 20, "unresolved_event_count": "",
                "source_coverage": "|".join(sorted(
                    name for name in ("DAILY", "PA", "SC") if name in bodies
                )),
                "last_trade_date": "", "instrument_status": "I",
                "_codal_records_observed": len(codal),
                "_a0_a1_rows_equal": False, "_identity_verified": True,
                "_identity_isin_reported": str(first_value(identity, ("cIsin", "cisin", "ISIN")) or ""),
                "_identity_isin_matches_catalog": bool(
                    first_value(identity, ("cIsin", "cisin", "ISIN"))
                    and str(first_value(identity, ("cIsin", "cisin", "ISIN"))).strip() == candidate["isin"]
                ),
                "_identity_endpoint_instrument_id": str(
                    first_value(identity, ("instrumentID", "instrumentId")) or ""
                ),
                "_inactivity_evidence": "DAILY_ZERO_ACTIVITY_AND_INFO_ZERO_LASTDATE_AVGVOLUME",
            }
        raise CaptureError(
            "A0 history missing and independent inactivity evidence is insufficient"
        )

    a1_aligned = bool(a1) and [x["date"] for x in a0] == [x["date"] for x in a1]
    last_trade = a0[-1]["date"]
    if last_trade > as_of:
        raise CaptureError("A0 last trade date exceeds market snapshot date")
    recent_a0 = [x for x in a0 if x["date"] <= as_of][-20:]
    if not recent_a0:
        raise CaptureError("no recent A0 observations")
    # Short history is retained as a data-quality condition, not silently discarded.

    # Daily-list dEven has been observed in both Gregorian (e.g. 20261229)
    # and Jalali (e.g. 14051208) YYYYMMDD form. Detect the calendar by year;
    # never feed Gregorian years to the Jalali converter.
    daily_by_date = {}
    for item in daily:
        raw_date = first_value(item, ("dEven", "deven", "DEven"))
        value = numeric(first_value(item, ("qTotCap", "qTotCap5J", "totalValue", "tval")))
        if raw_date is None:
            continue
        try:
            gdate = parse_tsetmc_daily_date(raw_date)
        except (TypeError, ValueError, OverflowError):
            continue
        daily_by_date[gdate] = value

    matched = [daily_by_date.get(x["date"]) for x in recent_a0]
    if "DAILY" not in bodies or any(v is None for v in matched):
        avg_turnover = ""
        data_gap = sum(v is None for v in matched) + (20 - len(recent_a0))
    else:
        avg_turnover = sum(matched) / len(matched)
        data_gap = max(0, 20 - len(recent_a0))
    if not a1_aligned:
        data_gap = max(data_gap, 20)

    z_titad = numeric(first_value(info, ("zTitad", "ztitad", "totalShares", "shareCount")))
    last_close = numeric(a0[-1]["close"])
    market_cap = z_titad * last_close if z_titad and last_close else ""

    action_types = []
    if "PA" in bodies and pa:
        action_types.append("PA")
    if "SC" in bodies and sc:
        action_types.append("SC")
    actions_complete = "PA" in bodies and "SC" in bodies
    action_count = len(pa) + len(sc) if actions_complete else ""
    unresolved = len(pa) + len(sc) if actions_complete else ""  # Raw PA/SC records remain unreconciled to legal CODAL events.
    active = last_trade >= as_of - timedelta(days=7) and any(x["volume"] > 0 for x in recent_a0)
    coverage = set()
    for name in ("A0", "DAILY", "PA", "SC"):
        if name in bodies:
            coverage.add(name)
    if a1_aligned:
        coverage.add("A1")
    if "CODAL" in bodies:
        coverage.add("TSETMC_CODAL_MIRROR")
    return {
        "as_of_date": as_of.isoformat(), "symbol": candidate["symbol"], "slug": candidate["slug"],
        "ins_code": candidate["ins_code"], "isin": candidate["isin"],
        "company_name": candidate["company_name"], "sector_code": candidate["sector_code"],
        "avg_daily_turnover_20d": avg_turnover, "market_cap": market_cap,
        "trading_days_20d": len(recent_a0),
        "positive_volume_days_20d": sum(x["volume"] > 0 for x in recent_a0),
        "corporate_action_count": action_count,
        "corporate_action_types": "|".join(action_types),
        "data_gap_days": data_gap, "unresolved_event_count": unresolved,
        "source_coverage": "|".join(sorted(coverage)),
        "last_trade_date": last_trade.isoformat(),
        "instrument_status": "A" if active else "I",
        "_codal_records_observed": len(codal),
        "_a0_a1_rows_equal": a1_aligned,
        "_identity_verified": True,
        "_identity_isin_reported": str(provider_isin).strip() if provider_isin else "",
        "_identity_isin_matches_catalog": bool(provider_isin and str(provider_isin).strip() == candidate["isin"]),
        "_identity_endpoint_instrument_id": str(provider_instrument_id).strip() if provider_instrument_id else "",
    }


def selection_eligible(metrics_rows: int, minimum_metrics_rows: int) -> bool:
    """A partial capture may proceed to the fail-closed selector when enough rows exist."""
    if minimum_metrics_rows < 60:
        raise ValueError("minimum_metrics_rows must be at least 60")
    return metrics_rows >= minimum_metrics_rows



def acquire_symbol_offline(
    row: dict, raw_root: Path, expected_artifacts: dict
):
    """Parse only previously captured raw bytes; never request or mutate files."""
    folder = raw_root / row["slug"]
    bodies, coverage, errors, warnings, artifacts = {}, [], [], [], {}
    expected = {
        "A0": None, "A1": None, "DAILY": ("closingPriceDaily", list),
        "PA": ("priceAdjust", list), "SC": ("instrumentShareChange", list),
        "IDENTITY": ("instrumentIdentity", dict), "INFO": ("instrumentInfo", dict),
        "CODAL": ("preparedData", list),
    }
    urls = endpoint_urls(row["ins_code"], row["symbol"])
    for name, url in urls.items():
        target = folder / f"{name.lower()}.response"
        recorded = expected_artifacts.get(name)
        try:
            if not isinstance(recorded, dict) or not recorded.get("sha256"):
                raise CaptureError(f"{name}: source is absent from the acquisition manifest")
            recorded_path = Path(recorded.get("path", target))
            if not recorded_path.is_absolute():
                recorded_path = raw_root / row["slug"] / recorded_path.name
            if recorded_path.resolve() != target.resolve():
                raise CaptureError(f"{name}: manifest path does not match expected raw response")
            if not target.is_file():
                raise CaptureError(f"{name}: raw response file is missing")
            raw = target.read_bytes()
            digest = sha(raw)
            if len(raw) != recorded.get("bytes", len(raw)):
                raise CaptureError(f"{name}: raw response byte count differs from manifest")
            if digest != recorded["sha256"]:
                raise CaptureError(
                    f"{name}: raw response hash mismatch; "
                    f"manifest={recorded['sha256']}, actual={digest}"
                )
            parsed = parse_source_response(name, raw, expected)
            artifacts[name] = {
                "path": str(target), "bytes": len(raw), "sha256": digest,
                "url": recorded.get("url", url), "offline_source": True,
                "recovered_invalid_cache": False,
            }
            bodies[name] = parsed
            coverage.append(
                name if name in {"A0", "A1", "DAILY", "PA", "SC"}
                else "CODAL" if name == "CODAL" else None
            )
        except Exception as exc:
            message = f"{name}: {type(exc).__name__}: {exc}"
            (errors if name in {"A0", "IDENTITY", "INFO"} else warnings).append(message)
    return bodies, sorted({x for x in coverage if x}), errors, warnings, artifacts


def run_offline_rebuild(args, parser) -> int:
    """Rebuild a provisional snapshot from immutable captured artifacts only."""
    source = args.offline_rebuild.resolve()
    output = args.output_dir.resolve()
    if not source.is_dir():
        parser.error("--offline-rebuild must point to an existing capture directory")
    if output == source or source in output.parents:
        parser.error("offline output must be outside the source capture directory")
    if output.exists() and any(output.iterdir()):
        parser.error("offline output directory must be new or empty")
    source_manifest_path = source / "capture_manifest.json"
    if not source_manifest_path.is_file():
        raise CaptureError("offline source capture_manifest.json is missing")
    source_manifest = json.loads(source_manifest_path.read_text(encoding="utf-8"))
    catalog_digest = sha(args.catalog.read_bytes())
    if source_manifest.get("catalog_sha256") != catalog_digest:
        raise CaptureError("offline catalog SHA256 does not match source capture manifest")

    last_path = source / "raw" / "last_possible_trading_day.response"
    if not last_path.is_file():
        raise CaptureError("offline LastPossibleDeven raw response is missing")
    last_raw = last_path.read_bytes()
    last_record = source_manifest.get("last_possible_trading_day") or {}
    last_digest = sha(last_raw)
    if (not last_record.get("sha256") or last_record["sha256"] != last_digest
            or last_record.get("bytes", len(last_raw)) != len(last_raw)):
        raise CaptureError("offline LastPossibleDeven raw response hash mismatch")
    as_of = parse_last_day(last_raw.decode("utf-8-sig", errors="replace"))
    if source_manifest.get("as_of_date") != as_of.isoformat():
        raise CaptureError("offline LastPossibleDeven date differs from source manifest")

    rows = load_catalog(args.catalog)
    if args.limit:
        rows = rows[:args.limit]
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": "marketsage.pilot.snapshot.capture.v1",
        "mode": "OFFLINE_REBUILD",
        "source_capture_dir": str(source),
        "source_manifest_sha256": sha(source_manifest_path.read_bytes()),
        "as_of_date": as_of.isoformat(),
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "catalog_sha256": catalog_digest,
        "candidate_count": len(rows),
        "completed": [], "inactive": [], "blocked": {},
        "market_fourth_no_price_history": [], "warnings": {},
        "raw_sources": {}, "classifications": {},
        "last_possible_trading_day": {
            "path": str(last_path), "bytes": len(last_raw), "sha256": last_digest,
            "source_capture_dir": str(source),
        },
        "production_approved": False,
    }
    output_rows = []
    for index, candidate in enumerate(rows, 1):
        symbol_artifacts = source_manifest.get("raw_sources", {}).get(
            candidate["slug"], {}
        )
        bodies, coverage, errors, warnings, artifacts = acquire_symbol_offline(
            candidate, source / "raw", symbol_artifacts
        )
        if warnings:
            manifest["warnings"][candidate["slug"]] = warnings
        try:
            derived = derive_row(candidate, bodies, as_of)
            derived["_capture_errors"] = errors
            derived["_capture_warnings"] = warnings
            status = derived.get("_classification_status") or (
                "active" if derived["instrument_status"] == "A" else "inactive"
            )
            if status == "active":
                output_rows.append(derived)
            evidence = {
                key: derived[key]
                for key in (
                    "_identity_verified", "_identity_endpoint_instrument_id",
                    "_identity_isin_reported", "_identity_isin_matches_catalog",
                    "_classification_status", "_market_group_field",
                    "_market_group_title", "_a0_a1_missing",
                    "_codal_records_observed", "_inactivity_evidence",
                    "source_coverage", "instrument_status",
                    "last_trade_date", "trading_days_20d", "positive_volume_days_20d",
                    "data_gap_days", "_a0_a1_rows_equal",
                ) if key in derived
            }
            record_manifest_classification(manifest, candidate["slug"], status, evidence)
            manifest["raw_sources"][candidate["slug"]] = artifacts
        except Exception as exc:
            details = [*errors, *warnings]
            reason = list(dict.fromkeys(
                [f"{type(exc).__name__}: {exc}", *details]
            ))
            record_manifest_classification(
                manifest, candidate["slug"], "blocked", {"reason": reason}
            )
            manifest["raw_sources"][candidate["slug"]] = artifacts
            manifest["warnings"].pop(candidate["slug"], None)
        atomic_json(output / "capture_manifest.json", manifest)
        classification = manifest.get("classifications", {}).get(
            candidate["slug"], {}
        )
        label = (
            "OK" if candidate["slug"] in manifest["completed"]
            else "MARKET4_NO_PRICE"
            if classification.get("status") == "market_fourth_no_price_history"
            else "BLOCKED"
        )
        print(
            f"[{index}/{len(rows)}] {candidate['symbol']} {label}",
            flush=True,
        )

    with (output / "pilot_snapshot_metrics.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in output_rows:
            writer.writerow({key: row.get(key, "") for key in FIELDS})
    manifest["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["metrics_rows"] = len(output_rows)
    manifest["active_candidate_count"] = len(output_rows)
    manifest["inactive_candidate_count"] = len(manifest["inactive"])
    manifest["market_fourth_no_price_history_count"] = len(
        manifest.get("market_fourth_no_price_history", [])
    )
    eligible = selection_eligible(len(output_rows), args.minimum_metrics_rows)
    manifest["selection_eligible"] = eligible
    manifest["selection_eligibility_minimum_metrics_rows"] = args.minimum_metrics_rows
    if manifest["blocked"]:
        manifest["status"] = (
            "CAPTURE_PARTIAL_USABLE_WITH_BLOCKERS" if eligible
            else "CAPTURE_INSUFFICIENT_ROWS_WITH_BLOCKERS"
        )
    elif manifest.get("market_fourth_no_price_history"):
        manifest["status"] = "CAPTURE_COMPLETE_WITH_NON_PRICE_MARKET"
    else:
        manifest["status"] = (
            "CAPTURE_COMPLETE_WITH_WARNINGS" if manifest["warnings"]
            else "CAPTURE_COMPLETE"
        )
    manifest["production_approved"] = False
    manifest["network_requests_made"] = 0
    manifest["adjusted_prices_generated"] = False
    atomic_json(output / "capture_manifest.json", manifest)
    print(json.dumps({k: manifest[k] for k in (
        "status", "as_of_date", "candidate_count", "active_candidate_count",
        "inactive_candidate_count", "metrics_rows", "selection_eligible", "blocked"
    )}, ensure_ascii=False, indent=2))
    return 0 if eligible else 2




def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=0, help="0 captures all candidates")
    parser.add_argument("--minimum-metrics-rows", type=int, default=60,
                        help="minimum verified rows required to run the fail-closed selector")
    parser.add_argument("--pace", type=float, default=0.25)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument(
        "--offline-rebuild", type=Path, default=None, metavar="SOURCE_CAPTURE_DIR",
        help="rebuild from an existing capture raw/ directory without network access",
    )
    args = parser.parse_args()
    if args.minimum_metrics_rows < 60:
        parser.error("--minimum-metrics-rows must be at least 60")
    if args.offline_rebuild is not None:
        return run_offline_rebuild(args, parser)
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    rows = load_catalog(args.catalog)
    if args.limit:
        rows = rows[:args.limit]

    # Preserve the provider response even when its date format changes or parsing fails.
    (out / "raw").mkdir(exist_ok=True)
    last_path = out / "raw" / "last_possible_trading_day.response"
    last_raw = request(LAST_DAY, args.timeout, args.retries, args.pace)
    as_of = parse_last_day(last_raw.decode("utf-8-sig", errors="replace"))
    manifest_path = out / "capture_manifest.json"
    catalog_digest = sha(args.catalog.read_bytes())
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("catalog_sha256") != catalog_digest or manifest.get("as_of_date") != as_of.isoformat():
            raise CaptureError("existing capture belongs to a different catalog or market date")
    else:
        manifest = {"schema": "marketsage.pilot.snapshot.capture.v1", "as_of_date": as_of.isoformat(),
                    "started_at_utc": datetime.now(timezone.utc).isoformat(),
                    "catalog_sha256": catalog_digest, "candidate_count": len(rows),
                    "completed": [], "inactive": [], "blocked": {},
                    "market_fourth_no_price_history": [], "warnings": {}, "raw_sources": {},
                    "classifications": {}, "production_approved": False}
    manifest.setdefault("classifications", {})
    manifest.setdefault("completed", [])
    manifest.setdefault("inactive", [])
    manifest.setdefault("blocked", {})
    manifest.setdefault("market_fourth_no_price_history", [])
    manifest.setdefault("warnings", {})
    manifest.setdefault("raw_sources", {})

    manifest["last_possible_trading_day"] = persist_last_day_evidence(
        last_path, last_raw, as_of
    )

    output_rows = []
    for index, candidate in enumerate(rows, 1):
        errors, warnings = [], []
        try:
            bodies, coverage, errors, warnings, artifacts = acquire_symbol(
                candidate, out / "raw", args.timeout, args.retries, args.pace
            )

            # Preserve the previous manifest snapshot for integrity checks.
            previous_artifacts = manifest.get("raw_sources", {}).get(
                candidate["slug"], {}
            )

            if warnings:
                manifest.setdefault("warnings", {})[candidate["slug"]] = warnings
            else:
                manifest.setdefault("warnings", {}).pop(candidate["slug"], None)

            # Validate against the previous manifest snapshot before replacing it.
            validate_artifact_hashes(previous_artifacts, artifacts)

            # Persist validated acquisition evidence before derivation, so a
            # downstream derivation failure does not lose this attempt's sources.
            manifest.setdefault("raw_sources", {})[candidate["slug"]] = artifacts

            derived = derive_row(candidate, bodies, as_of)
            derived["_capture_errors"] = errors
            derived["_capture_warnings"] = warnings
            status = "active" if derived["instrument_status"] == "A" else "inactive"
            if status == "active":
                output_rows.append(derived)

            evidence = {
                key: derived[key]
                for key in (
                    "_identity_verified",
                    "_identity_endpoint_instrument_id",
                    "_identity_isin_reported",
                    "_identity_isin_matches_catalog",
                    "_classification_status",
                    "_market_group_field",
                    "_market_group_title",
                    "_a0_a1_missing",
                    "_codal_records_observed",
                    "_inactivity_evidence",
                    "source_coverage",
                    "instrument_status",
                    "last_trade_date",
                    "trading_days_20d",
                    "positive_volume_days_20d",
                    "data_gap_days",
                    "_a0_a1_rows_equal",
                )
                if key in derived
            }
            record_manifest_classification(
                manifest, candidate["slug"], status, evidence
            )
        except Exception as exc:
            # Keep source-acquisition failures alongside the downstream failure.
            # This prevents a generic "required source missing" message from
            # hiding the actual provider/parser error (for example HTTP 200,
            # zero-byte A0 response).
            details = []
            details.extend(errors)
            details.extend(warnings)
            reason = list(dict.fromkeys(
                [f"{type(exc).__name__}: {exc}", *details]
            ))
            record_manifest_classification(
                manifest,
                candidate["slug"],
                "blocked",
                {"reason": reason},
            )
            # Do not carry warnings from an earlier attempt into this result.
            manifest.setdefault("warnings", {}).pop(candidate["slug"], None)

        atomic_json(manifest_path, manifest)
        classification = manifest.get("classifications", {}).get(
            candidate["slug"], {}
        )
        label = (
            "OK" if candidate["slug"] in manifest["completed"]
            else "MARKET4_NO_PRICE"
            if classification.get("status") == "market_fourth_no_price_history"
            else "BLOCKED"
        )
        print(f"[{index}/{len(rows)}] {candidate['symbol']} {label}", flush=True)

    csv_path = out / "pilot_snapshot_metrics.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in output_rows:
            writer.writerow({key: row.get(key, "") for key in FIELDS})
    manifest["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    manifest["metrics_rows"] = len(output_rows)
    manifest["active_candidate_count"] = len(output_rows)
    manifest["inactive_candidate_count"] = len(manifest.get("inactive", []))
    manifest["market_fourth_no_price_history_count"] = len(
        manifest.get("market_fourth_no_price_history", [])
    )
    eligible = selection_eligible(len(output_rows), args.minimum_metrics_rows)
    manifest["selection_eligible"] = eligible
    manifest["selection_eligibility_minimum_metrics_rows"] = args.minimum_metrics_rows
    if manifest["blocked"]:
        manifest["status"] = (
            "CAPTURE_PARTIAL_USABLE_WITH_BLOCKERS" if eligible
            else "CAPTURE_INSUFFICIENT_ROWS_WITH_BLOCKERS"
        )
    elif manifest.get("market_fourth_no_price_history"):
        manifest["status"] = "CAPTURE_COMPLETE_WITH_NON_PRICE_MARKET"
    else:
        manifest["status"] = "CAPTURE_COMPLETE_WITH_WARNINGS" if manifest.get("warnings") else "CAPTURE_COMPLETE"
    atomic_json(manifest_path, manifest)
    print(json.dumps({k: manifest[k] for k in (
        "status", "as_of_date", "candidate_count", "active_candidate_count",
        "inactive_candidate_count", "metrics_rows", "selection_eligible", "blocked"
    )}, ensure_ascii=False, indent=2))
    # A non-zero exit is reserved for captures that cannot safely enter selection.
    # The selector itself remains responsible for enforcing all cohort constraints.
    return 0 if eligible else 2


if __name__ == "__main__":
    raise SystemExit(main())
