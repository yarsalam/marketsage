#!/usr/bin/env python3
"""MarketSage TSETMC historical acquisition downloader.

Downloads and preserves, independently:
  * Members chart API A0 and A1 histories
  * CDN daily closing-price history (n=0)
  * CDN price-adjustment records
  * CDN instrument share-change records
  * CDN instrument identity
  * Service last-possible-trading-day response

This is an acquisition tool only. It does not calculate adjustment factors,
merge PA/SC events, build a legal event ledger, or approve data for production.
All raw HTTP response bodies are retained byte-for-byte before decompression.
The destination directory must not already exist.

Only Python's standard library is required.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import re
import sys
import time
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

VERSION = "1.0.0"
CDN = "https://cdn.tsetmc.com/api"
MEMBERS = "https://members.tsetmc.com/tsev2/chart/data/Financial.aspx"
LAST_DAY = "https://service.tsetmc.com/tsev2/data/TseClient2.aspx?t=LastPossibleDeven"
A0_FIELDS = ["date", "high", "low", "open", "last", "volume", "close"]
HEADERS = {
    "User-Agent": "MarketSage-research-acquisition/1.0 (+read-only; bounded requests)",
    "Referer": "https://www.tsetmc.com/",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Encoding": "identity",
    "Connection": "close",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_json(path: Path, obj: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def decode_transport(raw: bytes, headers: dict[str, str] | None = None) -> tuple[bytes, list[str]]:
    """Decode gzip/deflate when indicated by magic bytes or HTTP headers."""
    h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    data = raw
    notes: list[str] = []
    for _ in range(4):
        encoding = h.get("content-encoding", "").lower().strip()
        if data.startswith(b"\x1f\x8b") or encoding == "gzip":
            data = gzip.decompress(data)
            notes.append("gzip")
            h.pop("content-encoding", None)
            continue
        if data.startswith(b"\x78") or encoding == "deflate":
            try:
                data = zlib.decompress(data)
                notes.append("zlib_deflate")
            except zlib.error:
                data = zlib.decompress(data, -zlib.MAX_WBITS)
                notes.append("raw_deflate")
            h.pop("content-encoding", None)
            continue
        break
    return data, notes


def retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value.strip()))
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
            return max(0.0, (dt - datetime.now(dt.tzinfo or timezone.utc)).total_seconds())
        except Exception:
            return None


def fetch(url: str, timeout: int, retries: int, pace: float,
          metrics: list[dict[str, Any]]) -> tuple[bytes, dict[str, str], int]:
    """Fetch full body. Retry network/5xx and 429; do not retry other 4xx."""
    last_error: str | None = None
    for attempt in range(retries + 1):
        req = Request(url, headers=HEADERS, method="GET")
        started = time.monotonic()
        try:
            with urlopen(req, timeout=timeout) as response:
                body = response.read()
                status = int(getattr(response, "status", 200))
                headers = dict(response.headers.items())
            elapsed = round(time.monotonic() - started, 3)
            metrics.append({"url": url, "attempt": attempt + 1, "http_status": status,
                            "elapsed_seconds": elapsed, "transport_bytes": len(body),
                            "result": "HTTP_OK" if status == 200 else "HTTP_NON_200"})
            if status != 200:
                raise RuntimeError(f"Unexpected HTTP status {status} for {url}")
            if pace > 0:
                time.sleep(pace)
            return body, headers, status
        except HTTPError as exc:
            elapsed = round(time.monotonic() - started, 3)
            status = int(exc.code)
            retry_after = retry_after_seconds(exc.headers.get("Retry-After")) if exc.headers else None
            detail = f"HTTP {status}: {exc.reason}"
            metrics.append({"url": url, "attempt": attempt + 1, "http_status": status,
                            "elapsed_seconds": elapsed, "result": "HTTP_ERROR",
                            "error": detail, "retry_after_seconds": retry_after})
            last_error = detail
            if status not in (429, 500, 502, 503, 504) or attempt >= retries:
                raise RuntimeError(f"{detail} for {url}") from exc
            delay = retry_after if retry_after is not None else min(2 ** attempt, 15)
            time.sleep(min(delay, 60.0))
        except (URLError, TimeoutError, OSError, zlib.error) as exc:
            elapsed = round(time.monotonic() - started, 3)
            detail = f"{type(exc).__name__}: {exc}"
            metrics.append({"url": url, "attempt": attempt + 1, "elapsed_seconds": elapsed,
                            "result": "NETWORK_ERROR", "error": detail})
            last_error = detail
            if attempt >= retries:
                raise RuntimeError(f"Failed to fetch {url}: {detail}") from exc
            time.sleep(min(2 ** attempt, 15))
        except Exception as exc:
            elapsed = round(time.monotonic() - started, 3)
            detail = f"{type(exc).__name__}: {exc}"
            metrics.append({"url": url, "attempt": attempt + 1, "elapsed_seconds": elapsed,
                            "result": "ERROR", "error": detail})
            last_error = detail
            if attempt >= retries:
                raise RuntimeError(f"Failed to fetch {url}: {detail}") from exc
            time.sleep(min(2 ** attempt, 15))
    raise RuntimeError(f"Failed to fetch {url}: {last_error or 'unknown error'}")


def probe(url: str, timeout: int, retries: int, pace: float,
          metrics: list[dict[str, Any]]) -> dict[str, Any]:
    """Bounded connectivity probe: read at most 8 KiB then close the response."""
    last_error: str | None = None
    for attempt in range(retries + 1):
        req = Request(url, headers=HEADERS, method="GET")
        started = time.monotonic()
        try:
            with urlopen(req, timeout=timeout) as response:
                # read1 returns available bytes from one underlying read. read(amt)
                # may wait for the full 8 KiB or EOF when a keep-alive server sends
                # a smaller response body, defeating this probe's bounded-read contract.
                sample = response.read1(8192) if hasattr(response, "read1") else response.read(8192)
                status = int(getattr(response, "status", 200))
                headers = dict(response.headers.items())
            elapsed = round(time.monotonic() - started, 3)
            item = {"url": url, "http_status": status, "elapsed_seconds": elapsed,
                    "sample_bytes": len(sample), "content_type": headers.get("Content-Type"),
                    "content_encoding": headers.get("Content-Encoding"),
                    "sample_sha256": sha256(sample), "result": "HTTP_OK" if status == 200 else "HTTP_NON_200"}
            metrics.append({**item, "attempt": attempt + 1})
            if pace > 0:
                time.sleep(pace)
            if status != 200:
                raise RuntimeError(f"HTTP {status}")
            return item
        except HTTPError as exc:
            status = int(exc.code)
            detail = f"HTTP {status}: {exc.reason}"
            metrics.append({"url": url, "attempt": attempt + 1, "http_status": status,
                            "result": "HTTP_ERROR", "error": detail})
            last_error = detail
            if status not in (429, 500, 502, 503, 504) or attempt >= retries:
                return {"url": url, "result": "FAILED", "error": detail}
            delay = retry_after_seconds(exc.headers.get("Retry-After")) if exc.headers else None
            time.sleep(min(delay if delay is not None else 2 ** attempt, 60.0))
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            metrics.append({"url": url, "attempt": attempt + 1, "result": "NETWORK_ERROR", "error": detail})
            last_error = detail
            if attempt >= retries:
                return {"url": url, "result": "FAILED", "error": detail}
            time.sleep(min(2 ** attempt, 15))
    return {"url": url, "result": "FAILED", "error": last_error or "unknown error"}


def parse_a0_a1(decoded: bytes) -> list[list[Any]]:
    text = decoded.decode("utf-8-sig", errors="strict").strip()
    if not text or "<html" in text[:500].lower() or "<!doctype" in text[:500].lower():
        raise ValueError("Empty/HTML response; refusing to parse as chart CSV")
    rows: list[list[Any]] = []
    for record in text.replace("\r", "").replace("\n", "").split(";"):
        record = record.strip()
        if not record:
            continue
        parts = [part.strip() for part in record.split(",")]
        if len(parts) != 7:
            raise ValueError(f"Expected 7 fields, got {len(parts)}: {record[:120]}")
        d = parts[0]
        if len(d) != 8 or not d.isdigit():
            raise ValueError(f"Invalid YYYYMMDD date: {d}")
        try:
            date = datetime.strptime(d, "%Y%m%d").date().isoformat()
            numbers = [int(value) for value in parts[1:]]
        except ValueError as exc:
            raise ValueError(f"Invalid date/numeric field in record: {record[:120]}") from exc
        rows.append([date, *numbers])
    if not rows:
        raise ValueError("No chart rows parsed")
    dates = [str(row[0]) for row in rows]
    if len(dates) != len(set(dates)):
        raise ValueError("Duplicate date in chart history")
    if dates != sorted(dates):
        raise ValueError("Chart rows are not sorted ascending; refusing silent reorder")
    return rows


def write_csv_exclusive(path: Path, rows: list[list[Any]]) -> None:
    with path.open("x", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(A0_FIELDS)
        writer.writerows(rows)


def parse_json_envelope(decoded: bytes, key: str, expected: type) -> tuple[Any, dict[str, Any]]:
    obj = json.loads(decoded.decode("utf-8-sig", errors="strict"))
    if not isinstance(obj, dict):
        raise ValueError(f"JSON root must be an object; got {type(obj).__name__}")
    if key not in obj:
        raise ValueError(f"Missing expected JSON key {key!r}; keys={list(obj)[:20]}")
    value = obj[key]
    if not isinstance(value, expected):
        raise ValueError(f"JSON key {key!r} must be {expected.__name__}; got {type(value).__name__}")
    count = len(value) if isinstance(value, (list, dict)) else None
    return obj, {"root_keys": list(obj.keys()), "payload_key": key,
                 "payload_type": type(value).__name__, "payload_count": count,
                 "payload_status": "EMPTY_VALID_RESPONSE" if count == 0 else "VALIDATED"}


def source_urls(ins_code: str) -> dict[str, str]:
    return {
        "A0": MEMBERS + f"?i={ins_code}&t=ph&a=0",
        "A1": MEMBERS + f"?i={ins_code}&t=ph&a=1",
        "daily": f"{CDN}/ClosingPrice/GetClosingPriceDailyList/{ins_code}/0",
        "price_adjust": f"{CDN}/ClosingPrice/GetPriceAdjustList/{ins_code}",
        "share_change": f"{CDN}/Instrument/GetInstrumentShareChange/{ins_code}",
        "identity": f"{CDN}/Instrument/GetInstrumentIdentity/{ins_code}",
        "last_possible_trading_day": LAST_DAY,
    }


def run_probe(args: argparse.Namespace) -> int:
    urls = source_urls(args.ins_code)
    metrics: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "schema": "marketsage.tsetmc.probe.v1", "script_version": VERSION,
        "symbol": args.symbol, "insCode": args.ins_code,
        "probed_at_utc": utc_now(), "scope": "HTTP connectivity only; bodies are truncated to 8 KiB",
        "sources": {}, "production_approved": False,
    }
    failed = 0
    for name, url in urls.items():
        print(f"PROBE_START {name}", flush=True)
        item = probe(url, args.timeout, args.retries, args.pace, metrics)
        result["sources"][name] = item
        print(f"PROBE_RESULT {name} {item.get('result')}", flush=True)
        if item.get("result") != "HTTP_OK":
            failed += 1
    result["request_metrics"] = metrics
    result["status"] = "ALL_ENDPOINTS_REACHABLE" if not failed else "SOME_ENDPOINTS_UNREACHABLE"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not failed else 2


def run_download(args: argparse.Namespace) -> int:
    out = Path(args.out).expanduser().resolve()
    if out.exists():
        raise SystemExit(f"Refusing to overwrite existing destination: {out}")
    out.mkdir(parents=True, exist_ok=False)
    raw_dir = out / "raw" / "tsetmc"
    raw_dir.mkdir(parents=True, exist_ok=False)

    urls = source_urls(args.ins_code)
    manifest: dict[str, Any] = {
        "schema": "marketsage.tsetmc.acquisition.v1",
        "script": Path(__file__).name,
        "script_version": VERSION,
        "symbol": args.symbol,
        "insCode": args.ins_code,
        "started_at_utc": utc_now(),
        "finished_at_utc": None,
        "status": "STARTED",
        "sources": {},
        "request_metrics": [],
        "cross_checks": {},
        "files": {},
        "limitations": [
            "Acquisition only: no corporate-action factors or adjusted OHLCV are calculated.",
            "PA and SC are preserved independently; no deduplication or event merging is performed.",
            "No legal event ledger is created; Codal/newspaper evidence remains a separate workflow.",
            "HTTP 200 and schema validation do not prove provider completeness or legal correctness.",
            "A0/A1 are chart API histories; full historical universe discovery is outside this script.",
        ],
        "production_approved": False,
        "adjusted_ohlcv_generated": False,
        "total_return_computed": False,
    }
    manifest_path = out / "acquisition_manifest.json"
    atomic_json(manifest_path, manifest)
    failures: list[str] = []

    def save_file(path: Path) -> None:
        data = path.read_bytes()
        manifest["files"][str(path.relative_to(out))] = {
            "bytes": len(data), "sha256": sha256(data)
        }
        atomic_json(manifest_path, manifest)

    def fetch_and_preserve(name: str, url: str, stem: str,
                           json_key: str | None = None,
                           json_expected: type = list) -> dict[str, Any] | None:
        try:
            raw, response_headers, status = fetch(
                url, args.timeout, args.retries, args.pace, manifest["request_metrics"]
            )
            raw_path = raw_dir / f"{stem}_transport_raw.bin"
            raw_path.write_bytes(raw)
            save_file(raw_path)
            decoded, decode_notes = decode_transport(raw, response_headers)
            meta: dict[str, Any] = {
                "url": url, "http_status": status,
                "retrieved_at_utc": utc_now(),
                "http_content_type": response_headers.get("Content-Type") or response_headers.get("content-type"),
                "http_content_encoding": response_headers.get("Content-Encoding") or response_headers.get("content-encoding"),
                "transport_bytes": len(raw), "decoded_bytes": len(decoded),
                "decompression": decode_notes,
                "transport_sha256": sha256(raw), "decoded_sha256": sha256(decoded),
            }
            ext = "json" if json_key else "txt"
            decoded_path = raw_dir / f"{stem}_decoded_payload.{ext}"
            decoded_path.write_bytes(decoded)
            save_file(decoded_path)
            if json_key:
                obj, validation = parse_json_envelope(decoded, json_key, json_expected)
                canonical_path = raw_dir / f"{stem}_raw.json"
                canonical_path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
                save_file(canonical_path)
                meta.update(validation)
            meta["status"] = "VALIDATED"
            manifest["sources"][name] = meta
            atomic_json(manifest_path, manifest)
            return meta
        except Exception as exc:
            failure = f"{name}: {type(exc).__name__}: {exc}"
            failures.append(failure)
            manifest["sources"][name] = {"url": url, "status": "FAILED", "error": failure}
            atomic_json(manifest_path, manifest)
            return None

    # A0/A1 chart histories.
    chart_dates: dict[str, list[str]] = {}
    for label in ("A0", "A1"):
        meta = fetch_and_preserve(label, urls[label], f"{label.lower()}")
        if meta is None:
            continue
        try:
            decoded_path = raw_dir / f"{label.lower()}_decoded_payload.txt"
            rows = parse_a0_a1(decoded_path.read_bytes())
            csv_path = raw_dir / f"{label.lower()}_history.csv"
            write_csv_exclusive(csv_path, rows)
            save_file(csv_path)
            dates = [str(row[0]) for row in rows]
            chart_dates[label] = dates
            meta.update({"rows": len(rows), "first_date": dates[0], "last_date": dates[-1],
                         "normalized_csv": str(csv_path.relative_to(out)),
                         "normalized_csv_sha256": sha256(csv_path.read_bytes())})
            atomic_json(manifest_path, manifest)
        except Exception as exc:
            failure = f"{label} parse: {type(exc).__name__}: {exc}"
            failures.append(failure)
            manifest["sources"][label]["status"] = "PARSE_FAILED"
            manifest["sources"][label]["error"] = failure
            atomic_json(manifest_path, manifest)

    # JSON sources. Keep raw envelopes and validate only their documented wrapper keys.
    fetch_and_preserve("daily", urls["daily"], "daily", "closingPriceDaily", list)
    fetch_and_preserve("price_adjust", urls["price_adjust"], "price_adjust", "priceAdjust", list)
    fetch_and_preserve("share_change", urls["share_change"], "share_change", "instrumentShareChange", list)
    fetch_and_preserve("identity", urls["identity"], "identity", "instrumentIdentity", dict)

    # Informational service endpoint. A failure here is recorded but does not invalidate
    # core histories/events because it is not a per-instrument historical data source.
    last_meta = fetch_and_preserve("last_possible_trading_day", urls["last_possible_trading_day"],
                                   "last_possible_trading_day")
    if last_meta is not None:
        decoded = (raw_dir / "last_possible_trading_day_decoded_payload.txt").read_text(
            encoding="utf-8-sig", errors="replace"
        ).strip()
        last_meta["response_text"] = decoded
        last_meta["date_tokens"] = re.findall(r"\b\d{8}\b", decoded)
        atomic_json(manifest_path, manifest)

    # Cross-checks: intentionally report differences rather than force equality.
    a0 = chart_dates.get("A0")
    a1 = chart_dates.get("A1")
    manifest["cross_checks"]["a0_a1_date_set_exact_match"] = (
        a0 == a1 if a0 is not None and a1 is not None else None
    )
    manifest["cross_checks"]["a0_a1_rows"] = {
        "A0": len(a0) if a0 is not None else None,
        "A1": len(a1) if a1 is not None else None,
    }
    if a0 is not None and a1 is not None and a0 != a1:
        failures.append("A0/A1 date lists differ")

    required = ("A0", "A1", "daily", "price_adjust", "share_change", "identity")
    missing_required = [name for name in required
                        if manifest["sources"].get(name, {}).get("status") != "VALIDATED"]
    manifest["cross_checks"]["missing_or_invalid_required_sources"] = missing_required
    manifest["cross_checks"]["last_day_endpoint_is_informational"] = True
    manifest["finished_at_utc"] = utc_now()
    manifest["status"] = "COMPLETE" if not failures and not missing_required else "PARTIAL"
    manifest["errors"] = failures
    atomic_json(manifest_path, manifest)
    print(json.dumps({
        "status": manifest["status"], "symbol": args.symbol, "insCode": args.ins_code,
        "output": str(out), "sources": {
            name: {"status": value.get("status"), "rows": value.get("rows", value.get("payload_count")),
                   "first_date": value.get("first_date"), "last_date": value.get("last_date")}
            for name, value in manifest["sources"].items()
        },
        "cross_checks": manifest["cross_checks"], "errors": failures,
        "production_approved": False,
        "manifest": str(manifest_path),
    }, ensure_ascii=False, indent=2))
    return 0 if manifest["status"] == "COMPLETE" else 2


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Acquire raw TSETMC histories/events for one exact insCode.")
    ap.add_argument("--symbol", required=True, help="Display ticker, e.g. فولاد")
    ap.add_argument("--ins-code", required=True, help="Exact primary TSETMC insCode")
    ap.add_argument("--out", help="New output directory (required except with --probe-only)")
    ap.add_argument("--timeout", type=int, default=40)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--pace", type=float, default=1.0,
                    help="Seconds between successful requests; default 1.0")
    ap.add_argument("--probe-only", action="store_true",
                    help="Bounded HTTP connectivity check; reads at most 8 KiB per endpoint")
    return ap


def main() -> int:
    args = build_parser().parse_args()
    if not args.ins_code.isdigit():
        raise SystemExit("--ins-code must contain digits only")
    if args.timeout <= 0 or args.retries < 0 or args.pace < 0:
        raise SystemExit("timeout must be >0; retries and pace must be >=0")
    if args.probe_only:
        return run_probe(args)
    if not args.out:
        raise SystemExit("--out is required unless --probe-only is used")
    return run_download(args)


if __name__ == "__main__":
    raise SystemExit(main())
