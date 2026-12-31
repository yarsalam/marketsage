#!/usr/bin/env python3
"""Download Codal corporate-action evidence for one or many Iranian symbols.

Read-only acquisition tool. Uses Codal's publicly accessible (undocumented)
search API. It does not infer event classification and does not download
TSETMC market data (A0/PA/SC).

Python: 3.10+
Dependencies: standard library only.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
from html.parser import HTMLParser
import json
import math
import mimetypes
import os
from pathlib import Path
import re
import sys
import time
from datetime import datetime, timezone
from email.message import Message
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, unquote, urljoin, urlparse
from urllib.request import Request, urlopen
from typing import Any

VERSION = "2.0.5"

# Last start time for throttling file-download HTTP requests.
_LAST_DOWNLOAD_HTTP_REQUEST_AT: float | None = None
API_ROOT = "https://search.codal.ir/api/search/"
CODAL_ROOT = "https://www.codal.ir/"
DEFAULT_OUTPUT = Path(
    "data/market-research/iran-equities/adjustment-evidence/_shared/codal-archive"
)
USER_AGENT = (
    "MarketSage-Codal-Evidence-Collector/2.0.2 "
    "(+read-only; archival research; contact: local project operator)"
)
PAGE_SIZE = 20  # observed default page size; Length is NOT page size in Codal API
MAX_FILE_BYTES = 150 * 1024 * 1024

# The plan intentionally targets corporate-action and shareholder-distribution
# evidence, not every monthly/financial report published by every issuer.
QUERY_PLAN = [
    {"id": "category-6-meetings", "Category": "6"},
    {"id": "category-7-capital-increase", "Category": "7"},
    {"id": "category-2-material-disclosures", "Category": "2"},
    {"id": "category-1-dividend-schedule", "Category": "1", "LetterType": "30"},
    {"id": "category-1-past-dividend-schedule", "Category": "1", "LetterType": "2225"},
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def json_write_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_immutable_bytes(path: Path, data: bytes) -> Path:
    """Write bytes without overwriting prior evidence; resolve collisions by SHA-256."""
    digest = sha256_bytes(data)
    target = path
    if target.exists():
        if sha256_file(target) == digest:
            return target
        target = target.with_name(f"{target.stem}.{digest[:16]}{target.suffix}")
        if target.exists():
            if sha256_file(target) == digest:
                return target
            target = target.with_name(f"{target.stem}.{digest}{target.suffix}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def safe_component(value: str, fallback: str = "item", limit: int = 100) -> str:
    value = (value or "").strip()
    value = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", value)
    value = re.sub(r"\s+", "_", value)
    value = value.strip("._ ")
    return (value or fallback)[:limit]


def normalize_symbol_text(value: str) -> str:
    return (value or "").replace("ي", "ی").replace("ك", "ک").strip()


def api_url(params: dict[str, Any]) -> str:
    return API_ROOT + "v2/q?" + urlencode({k: str(v) for k, v in params.items() if v is not None})


def http_get(url: str, *, timeout: int, max_bytes: int = MAX_FILE_BYTES,
             min_interval: float = 0.0) -> tuple[bytes, dict[str, str], int]:
    """GET with transient retries and optional global start-to-start pacing.

    min_interval applies to actual file HTTP request attempts, including retries.
    HTTP 429 is never retried. The search API keeps its separate --delay policy.
    """
    import errno
    import http.client
    import socket

    global _LAST_DOWNLOAD_HTTP_REQUEST_AT

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/html, application/pdf, */*;q=0.8",
        "Accept-Language": "fa,en;q=0.8",
        "Referer": CODAL_ROOT,
        "Connection": "close",
    }
    request = Request(url, headers=headers, method="GET")
    max_attempts = 3  # initial request + at most two retries
    retryable_http = {408, 500, 502, 503, 504}
    transient_errnos = {
        errno.ECONNRESET,
        errno.ECONNABORTED,
        errno.ETIMEDOUT,
        errno.EPIPE,
        errno.EHOSTUNREACH,
        errno.ENETUNREACH,
        errno.EAGAIN,
    }
    stats: dict[str, Any] = {
        "request_attempts": 0,
        "request_retries": 0,
        "request_retry_wait_seconds": 0.0,
        "request_pacing_wait_seconds": 0.0,
    }

    def attach_stats(exc: BaseException) -> None:
        try:
            setattr(exc, "_codal_request_stats", dict(stats))
        except Exception:
            pass

    def is_transient(exc: BaseException) -> bool:
        reason = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(reason, (TimeoutError, socket.timeout,
                                http.client.RemoteDisconnected,
                                http.client.IncompleteRead)):
            return True
        if isinstance(reason, OSError) and getattr(reason, "errno", None) in transient_errnos:
            return True
        message = str(reason).lower()
        return any(token in message for token in (
            "connection reset", "connection aborted", "timed out",
            "remote end closed connection", "temporarily unavailable",
        ))

    for attempt in range(1, max_attempts + 1):
        # Enforce a minimum interval between the starts of actual file requests.
        now = time.monotonic()
        if min_interval > 0 and _LAST_DOWNLOAD_HTTP_REQUEST_AT is not None:
            remaining = min_interval - (now - _LAST_DOWNLOAD_HTTP_REQUEST_AT)
            if remaining > 0:
                time.sleep(remaining)
                stats["request_pacing_wait_seconds"] += remaining
                now = time.monotonic()
        _LAST_DOWNLOAD_HTTP_REQUEST_AT = now
        stats["request_attempts"] = attempt

        try:
            with urlopen(request, timeout=timeout) as response:
                status = int(getattr(response, "status", 200))
                data = response.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ValueError(f"Response exceeded {max_bytes} bytes: {url}")
                response_headers = {k.lower(): v for k, v in response.headers.items()}
                response_headers["_marketsage_request_attempts"] = str(stats["request_attempts"])
                response_headers["_marketsage_request_retries"] = str(stats["request_retries"])
                response_headers["_marketsage_retry_wait_seconds"] = str(stats["request_retry_wait_seconds"])
                response_headers["_marketsage_pacing_wait_seconds"] = str(stats["request_pacing_wait_seconds"])
                return data, response_headers, status
        except HTTPError as exc:
            # Do not retry 429 or permanent errors. Retry only selected transient statuses.
            if exc.code not in retryable_http or attempt >= max_attempts:
                attach_stats(exc)
                raise
            try:
                exc.close()
            except Exception:
                pass
            stats["request_retries"] += 1
            delay = 1.0 * (2 ** (attempt - 1))
            time.sleep(delay)
            stats["request_retry_wait_seconds"] += delay
        except (URLError, TimeoutError, OSError,
                http.client.IncompleteRead, http.client.RemoteDisconnected) as exc:
            if attempt >= max_attempts or not is_transient(exc):
                # IncompleteRead is not an OSError; wrap it so the existing transfer
                # error handler can preserve the failure and its request metrics.
                if isinstance(exc, http.client.IncompleteRead):
                    wrapped = URLError(f"Incomplete response body after retries: {exc}")
                    attach_stats(wrapped)
                    raise wrapped from exc
                attach_stats(exc)
                raise
            stats["request_retries"] += 1
            delay = 1.0 * (2 ** (attempt - 1))
            time.sleep(delay)
            stats["request_retry_wait_seconds"] += delay
        except ValueError as exc:
            attach_stats(exc)
            raise

    exhausted = RuntimeError(f"HTTP request exhausted retry budget: {url}")
    attach_stats(exhausted)
    raise exhausted


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_search_response(body: bytes, content_type: str) -> tuple[list[dict[str, Any]], int | None, str]:
    """Parse JSON response; accept the documented XML fallback too."""
    text = body.decode("utf-8-sig", errors="replace")
    try:
        payload = json.loads(text)
        if isinstance(payload, list):
            return [x for x in payload if isinstance(x, dict)], None, "json-list"
        if not isinstance(payload, dict):
            raise ValueError("Unexpected Codal JSON root type")
        letters = payload.get("Letters") or payload.get("letters") or []
        total = payload.get("Total", payload.get("total"))
        try:
            total_int = int(total) if total is not None else None
        except (TypeError, ValueError):
            total_int = None
        return [x for x in letters if isinstance(x, dict)], total_int, "json"
    except json.JSONDecodeError:
        pass

    # XML responses use CodalLetterHeaderDto. ElementTree handles namespaces
    # and XML entities safely (unlike ad-hoc regular expressions).
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        preview = text[:250].replace("\n", " ")
        raise ValueError(f"Codal search response is neither JSON nor expected XML: {preview}") from exc

    letters: list[dict[str, Any]] = []
    total_int: int | None = None
    for elem in root.iter():
        tag = local_name(elem.tag)
        if tag in {"Total", "total"} and elem.text:
            try:
                total_int = int(elem.text.strip())
            except ValueError:
                pass
        if tag != "CodalLetterHeaderDto":
            continue
        row: dict[str, Any] = {}
        for child in list(elem):
            row[local_name(child.tag)] = child.text or ""
        letters.append(row)
    return letters, total_int, "xml"


def load_symbols(args: argparse.Namespace, timeout: int) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    if args.symbols:
        for raw in args.symbols.split(","):
            symbol = normalize_symbol_text(raw)
            if symbol:
                result.append({"symbol": symbol, "company_name": "", "ins_code": ""})
    elif args.symbols_file:
        path = Path(args.symbols_file)
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            sample = f.read(2048)
            f.seek(0)
            if "," in sample or "\n" in sample:
                reader = csv.DictReader(f)
                for row in reader:
                    symbol = normalize_symbol_text(row.get("symbol") or row.get("Symbol") or row.get("sy") or "")
                    if symbol:
                        result.append({
                            "symbol": symbol,
                            "company_name": row.get("company_name") or row.get("name") or row.get("n") or "",
                            "ins_code": row.get("ins_code") or row.get("insCode") or "",
                        })
            else:
                result = [{"symbol": normalize_symbol_text(x), "company_name": "", "ins_code": ""}
                          for x in f.read().splitlines() if x.strip()]
    elif args.all_listed:
        url = API_ROOT + "v1/companies"
        body, _, _ = http_get(url, timeout=timeout)
        companies = json.loads(body.decode("utf-8-sig"))
        for company in companies:
            if not isinstance(company, dict):
                continue
            symbol = normalize_symbol_text(str(company.get("sy", "")))
            state = company.get("st")
            # This is a preliminary Codal listed-company universe, not a
            # verified universe of common shares. Funds/delisted entities can remain.
            if state in (0, 1, "0", "1") and symbol and len(symbol) <= 8:
                result.append({
                    "symbol": symbol,
                    "company_name": str(company.get("n", "")),
                    "ins_code": "",
                })
    else:
        raise ValueError("Provide --symbols, --symbols-file, or --all-listed")

    dedup: dict[str, dict[str, str]] = {}
    for item in result:
        key = normalize_symbol_text(item["symbol"])
        if key not in dedup:
            dedup[key] = item
    final = list(dedup.values())

    if args.all_listed:
        snapshot_dir = Path(args.output_root) / "universe_snapshots"
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        snapshot = snapshot_dir / f"codal-listed-candidates-{stamp}.csv"
        with snapshot.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["symbol", "company_name", "ins_code"])
            writer.writeheader()
            writer.writerows(final)
        print(f"Saved preliminary Codal-listed universe snapshot: {snapshot}")

    return final


def read_json_file(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        raise RuntimeError(f"Checkpoint is corrupted; preserve it and inspect manually: {path}")


def query_parameters(symbol: str, query: dict[str, str], page: int) -> dict[str, str]:
    params = {
        "Symbol": symbol,
        "PageNumber": str(page),
        "Length": "-1",  # period length, not page size
        "search": "true",
        "TracingNo": "-1",
    }
    params.update({k: v for k, v in query.items() if k != "id"})
    return params


def select_query_plan(args: argparse.Namespace) -> list[dict[str, str]]:
    """Select a deterministic subset of the corporate-action query plan."""
    requested_raw = str(getattr(args, "query_ids", "") or "").strip()
    if args.scope == "all":
        if requested_raw:
            raise ValueError("--query-ids cannot be combined with --scope all")
        return [{"id": "all-categories", "Category": "-1"}]
    if not requested_raw:
        return QUERY_PLAN
    requested = {part.strip() for part in requested_raw.split(",") if part.strip()}
    if not requested:
        raise ValueError("--query-ids must contain at least one known query id")
    known = {item["id"] for item in QUERY_PLAN}
    unknown = sorted(requested - known)
    if unknown:
        raise ValueError(f"Unknown --query-ids: {', '.join(unknown)}")
    # Keep the canonical plan order regardless of CLI argument order.
    return [item for item in QUERY_PLAN if item["id"] in requested]


def letter_matches_query_filter(letter: dict[str, Any], query_ids: set[str] | None) -> bool:
    """When a query subset is explicit, download only letters discovered by it."""
    if query_ids is None:
        return True
    hits = set((letter.get("_marketSage") or {}).get("query_hits") or [])
    return bool(hits & query_ids)


def download_limit_reached(download_limit: int, newly_attempted_letters: int) -> bool:
    """A download limit counts letters newly attempted, not verified resume reuses."""
    return download_limit > 0 and newly_attempted_letters >= download_limit


def letter_key(letter: dict[str, Any]) -> str:
    tracing = str(letter.get("TracingNo") or letter.get("tracingNo") or "").strip()
    if tracing:
        return tracing
    serial = extract_serial(letter)
    if serial:
        return "serial-" + safe_component(serial, limit=80)
    return "record-" + sha256_bytes(json.dumps(letter, ensure_ascii=False, sort_keys=True).encode())[:24]


def extract_serial(letter: dict[str, Any]) -> str:
    for field in ("Url", "ExcelUrl", "AttachmentUrl", "PdfUrl"):
        value = str(letter.get(field) or "")
        if "LetterSerial=" in value:
            parsed = parse_qs(urlparse(value).query)
            serials = parsed.get("LetterSerial")
            if serials:
                return serials[0]
            m = re.search(r"LetterSerial=([^&]+)", value, re.I)
            if m:
                return unquote(m.group(1))
        if "/GetAll/" in value:
            tail = value.split("/GetAll/", 1)[1]
            return unquote(tail.split("/", 1)[0])
    return ""


def normalize_letter(letter: dict[str, Any], query_id: str) -> dict[str, Any]:
    row = dict(letter)
    row["_marketSage"] = {
        "query_hits": [query_id],
        "letter_serial": extract_serial(letter),
        "first_seen_utc": utc_now(),
    }
    return row


def merge_letter(existing: dict[str, Any], incoming: dict[str, Any], query_id: str) -> dict[str, Any]:
    merged = dict(existing)
    for key, value in incoming.items():
        if key != "_marketSage" and (key not in merged or merged[key] in (None, "")):
            merged[key] = value
    ms = dict(merged.get("_marketSage") or {})
    hits = list(ms.get("query_hits") or [])
    if query_id not in hits:
        hits.append(query_id)
    ms["query_hits"] = hits
    ms.setdefault("letter_serial", extract_serial(merged))
    ms.setdefault("first_seen_utc", utc_now())
    merged["_marketSage"] = ms
    return merged


class LinkParser(HTMLParser):
    """Collect URL-bearing HTML attributes, including button/form handlers."""
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = dict(attrs)
        for key in ("href", "src", "data-href", "data-url", "formaction", "onclick"):
            value = attrs_dict.get(key)
            if value:
                self.links.append(html.unescape(value.strip()))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def is_attachment_index_url(url: str) -> bool:
    """Codal sometimes puts Attachment.aspx in Url instead of Decision.aspx."""
    path = urlparse(url).path.lower().rstrip("/")
    return path.endswith("/attachment.aspx") or path == "attachment.aspx"


def likely_file_link(url: str) -> bool:
    parsed = urlparse(url)
    path = parsed.path.lower()
    ext = Path(path).suffix.lower()
    if ext in {".pdf", ".xls", ".xlsx", ".doc", ".docx", ".zip", ".rar", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".csv", ".txt"}:
        return True
    return any(token in path for token in ("downloadfile", "download", "attachment", "getfile", "filedownload"))


def extract_candidate_file_urls(page_text: str) -> list[str]:
    """Extract explicit file/download URLs from HTML and inline JavaScript.

    This intentionally does not treat generic images, scripts or stylesheets as
    evidence attachments. Only file extensions and known Codal download routes
    are returned; callers still restrict the host to Codal.
    """
    parser = LinkParser()
    parser.feed(page_text)
    candidates = list(parser.links)

    # Codal pages occasionally embed download routes in onclick handlers or JS
    # strings rather than exposing ordinary <a href="..."> links.
    patterns = [
        re.compile(r"(?i)(?:https?:)?//(?:www\.)?codal\.ir/?[^\"'<>\s]*?(?:DownloadFile|FileDownload)[^\"'<>\s)]*"),
        re.compile(r"(?i)(?:/|\b)(?:Reports/)?(?:DownloadFile|FileDownload)\.aspx\?[^\"'<>\s)]*"),
        re.compile(r"(?i)(?:https?:)?//(?:www\.)?codal\.ir/?[^\"'<>\s]*\.(?:pdf|xlsx?|docx?|zip|rar|jpe?g|png|tiff?)(?:\?[^\"'<>\s)]*)?"),
    ]
    for pattern in patterns:
        candidates.extend(match.group(0) for match in pattern.finditer(page_text))

    result: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        value = html.unescape(candidate).strip().strip("\"'()[]{};, ")
        value = value.replace(r"\/", "/")
        # Pull a URL out of inline JS such as window.open('/DownloadFile.aspx?...').
        match = re.search(r"(?i)((?:https?:)?//[^\s\"'<>]+|/?(?:Reports/)?(?:DownloadFile|FileDownload)\.aspx\?[^\s\"'<>]+)", value)
        if match:
            value = match.group(1)
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def detect_payload(body: bytes, content_type: str = "") -> dict[str, Any]:
    """Classify bytes by signature/content, never by URL extension alone."""
    head = body[:8192].lstrip(b"\xef\xbb\xbf\x00\t\r\n ").lower()
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    result: dict[str, Any] = {"detected_type": "unknown", "validation_status": "UNRECOGNIZED",
                              "content_type": ctype, "bytes": len(body)}
    html_start = head.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))
    if html_start:
        sample = head.decode("utf-8", errors="ignore")
        challenge_terms = ("تأیید کاربر", "کد امنیتی", "captcha", "security verification",
                           "thread was being aborted", "server error", "runtime error")
        if any(term in sample for term in challenge_terms):
            result.update(detected_type="html", validation_status="REJECTED_CHALLENGE_OR_ERROR")
        elif html_start:
            result.update(detected_type="html", validation_status="VALID_HTML")
        else:
            result.update(detected_type="html", validation_status="HTML_UNCONFIRMED")
        return result

    if body.startswith(b"%PDF-"):
        eof = body.rfind(b"%%EOF")
        if eof < 0:
            result.update(detected_type="pdf", validation_status="INCOMPLETE_PDF")
            return result
        suffix = body[eof + 5:]
        suffix_text = suffix.lstrip().lower()
        if suffix_text.startswith((b"<!doctype html", b"<html")):
            result.update(detected_type="pdf", validation_status="PDF_WITH_TRAILING_HTML_ERROR",
                          pdf_eof_end=eof + 5, trailing_bytes=len(suffix))
        elif suffix.strip():
            result.update(detected_type="pdf", validation_status="PDF_WITH_TRAILING_DATA",
                          pdf_eof_end=eof + 5, trailing_bytes=len(suffix))
        else:
            result.update(detected_type="pdf", validation_status="PDF_SIGNATURE_AND_EOF",
                          pdf_eof_end=eof + 5, trailing_bytes=len(suffix))
        return result

    signatures = [
        (b"\xff\xd8\xff", "jpeg", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
        (b"GIF87a", "gif", "image/gif"), (b"GIF89a", "gif", "image/gif"),
        (b"II*\x00", "tiff", "image/tiff"), (b"MM\x00*", "tiff", "image/tiff"),
        (b"PK\x03\x04", "zip_container", "application/zip"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole_container", "application/octet-stream"),
    ]
    for signature, kind, mime in signatures:
        if body.startswith(signature):
            result.update(detected_type=kind, detected_mime=mime, validation_status="SIGNATURE_VALID")
            return result
    if "text/html" in ctype:
        result.update(detected_type="html", validation_status="HTML_UNCONFIRMED")
    return result


def extract_content_disposition_filename(disposition: str) -> str:
    """Decode RFC 5987/2231 and legacy Content-Disposition filenames.

    Codal responses have been observed with UTF-8 Persian bytes incorrectly
    decoded as Latin-1 (for example Ø«Ø¨Øª instead of ثبت). That common
    mojibake is repaired only when the repaired value contains Arabic/Persian
    characters and the original value does not.
    """
    if not disposition:
        return ""

    from email.header import decode_header, make_header
    from urllib.parse import unquote_to_bytes

    value = ""

    # Prefer filename* (RFC 5987), including quoted values and optional language.
    match = re.search(
        r"(?:^|;)\s*filename\*\s*=\s*(?:\"((?:\\.|[^\"])*)\"|([^;]*))",
        disposition,
        re.I,
    )
    if match:
        token = (match.group(1) if match.group(1) is not None else match.group(2)).strip()
        token = token.replace(r'\"', '"').strip()
        try:
            charset = "utf-8"
            encoded = token
            pieces = token.split("'", 2)
            if len(pieces) == 3:
                charset = pieces[0] or "utf-8"
                encoded = pieces[2]
            raw = unquote_to_bytes(encoded)
            value = raw.decode(charset, errors="strict")
        except (LookupError, UnicodeDecodeError, ValueError):
            value = ""

    # Fall back to Python's RFC 2231/legacy parameter parser.
    if not value:
        msg = Message()
        msg["content-disposition"] = disposition
        try:
            parsed = msg.get_filename() or ""
            if isinstance(parsed, tuple):
                from email.utils import collapse_rfc2231_value
                parsed = collapse_rfc2231_value(parsed)
            value = str(make_header(decode_header(str(parsed)))) if parsed else ""
        except (TypeError, ValueError, LookupError):
            value = ""

    value = value.strip().strip('"')
    if not value:
        return ""

    # Some HTTP stacks expose raw UTF-8 header bytes as Latin-1 characters.
    if any(marker in value for marker in ("Ø", "Ù", "Û", "Ã", "Â")):
        try:
            repaired = value.encode("latin-1").decode("utf-8")
            has_arabic_original = any("\u0600" <= ch <= "\u06ff" for ch in value)
            has_arabic_repaired = any("\u0600" <= ch <= "\u06ff" for ch in repaired)
            if has_arabic_repaired and not has_arabic_original:
                value = repaired
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass

    return value


def content_filename(headers: dict[str, str], url: str, fallback: str, detected_type: str) -> str:
    disposition = headers.get("content-disposition", "")
    filename = extract_content_disposition_filename(disposition)
    if not filename:
        filename = Path(unquote(urlparse(url).path)).name
    filename = safe_component(filename, fallback=Path(fallback).name, limit=180)
    ext_by_type = {"pdf": ".pdf", "jpeg": ".jpg", "png": ".png", "gif": ".gif",
                   "tiff": ".tif", "html": ".html", "zip_container": ".zip"}
    detected_ext = ext_by_type.get(detected_type)
    if detected_ext:
        stem = Path(filename).stem or Path(fallback).stem or "download"
        return safe_component(stem, fallback="download") + detected_ext
    if Path(filename).suffix:
        return filename
    ctype = headers.get("content-type", "").split(";", 1)[0].lower()
    return safe_component(Path(filename).stem or Path(fallback).stem) + (mimetypes.guess_extension(ctype) or ".bin")


def write_download(url: str, destination_dir: Path, fallback_name: str, timeout: int, request_interval: float = 0.0) -> tuple[Path | None, str | None, dict[str, str], dict[str, Any]]:
    """Preserve exact response bytes; classify separately and derive PDF prefix only when safe."""
    try:
        body, headers, status = http_get(url, timeout=timeout, min_interval=request_interval)
        if status < 200 or status >= 300:
            return None, f"HTTP_{status}", headers, {"validation_status": "HTTP_ERROR"}
        validation = detect_payload(body, headers.get("content-type", ""))
        validation.update({
            "request_attempts": int(headers.get("_marketsage_request_attempts", "1")),
            "request_retries": int(headers.get("_marketsage_request_retries", "0")),
            "request_retry_wait_seconds": float(headers.get("_marketsage_retry_wait_seconds", "0")),
            "request_pacing_wait_seconds": float(headers.get("_marketsage_pacing_wait_seconds", "0")),
        })
        detected = str(validation.get("detected_type", "unknown"))
        destination_dir.mkdir(parents=True, exist_ok=True)
        filename = content_filename(headers, url, fallback_name, detected)
        source_filename = extract_content_disposition_filename(headers.get("content-disposition", ""))
        validation.update({"source_filename": source_filename or None,
                          "stored_filename": filename,
                          "content_disposition": headers.get("content-disposition", "")})
        # Always keep the exact downloaded response as immutable raw evidence.
        if validation["validation_status"] in {"REJECTED_CHALLENGE_OR_ERROR", "HTML_UNCONFIRMED", "INCOMPLETE_PDF", "UNRECOGNIZED"}:
            suffix = ".response.html" if detected == "html" else ".response.bin"
            raw_name = safe_component(Path(fallback_name).stem) + suffix
            raw_path = write_immutable_bytes(destination_dir / raw_name, body)
            validation.update(raw_path=str(raw_path), raw_sha256=sha256_bytes(body))
            return None, validation["validation_status"], headers, validation

        if detected == "pdf" and validation["validation_status"] == "PDF_WITH_TRAILING_HTML_ERROR":
            # Keep the exact response and a separately derived PDF candidate.
            # Neither artifact may overwrite a different response from an earlier run.
            raw_path = write_immutable_bytes(
                destination_dir / (Path(filename).stem + ".response.raw"), body
            )
            derived_dir = destination_dir / "derived"
            prefix = body[:int(validation["pdf_eof_end"])]
            derived_path = write_immutable_bytes(derived_dir / filename, prefix)
            validation.update(raw_path=str(raw_path), raw_sha256=sha256_bytes(body),
                              derived_path=str(derived_path), derived_sha256=sha256_bytes(prefix),
                              stored_path=str(derived_path), stored_filename=derived_path.name,
                              validation_status="PDF_CANDIDATE_TRAILING_SERVER_ERROR")
            return derived_path, None, headers, validation

        digest = sha256_bytes(body)
        target = write_immutable_bytes(destination_dir / filename, body)
        validation.update(raw_path=str(target), raw_sha256=digest,
                          stored_path=str(target), stored_filename=target.name)
        return target, None, headers, validation
    except HTTPError as exc:
        error_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        request_stats = getattr(exc, "_codal_request_stats", {})
        return None, f"HTTP_{exc.code}", error_headers, {"validation_status": "HTTP_ERROR", **request_stats}
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        request_stats = getattr(exc, "_codal_request_stats", {})
        return None, f"{type(exc).__name__}: {exc}", {}, {"validation_status": "TRANSFER_ERROR", **request_stats}

def _manifest_record_path(value: Any) -> Path | None:
    if not value:
        return None
    path = Path(str(value))
    if not path.is_absolute():
        cwd_candidate = Path.cwd() / path
        if cwd_candidate.exists():
            return cwd_candidate
        try:
            project_root = Path(__file__).resolve().parents[4]
            root_candidate = project_root / path
            if root_candidate.exists():
                return root_candidate
        except (IndexError, OSError):
            pass
        return cwd_candidate
    return path


def manifest_record_is_reusable(record: dict[str, Any]) -> bool:
    """Return True only for a previously accepted file whose bytes still match."""
    if record.get("status") not in {"DOWNLOADED", "DOWNLOADED_CANDIDATE"}:
        return False
    path = _manifest_record_path(record.get("path"))
    expected_hash = str(record.get("sha256") or "")
    if path is None or not path.is_file() or not expected_hash:
        return False
    try:
        if sha256_file(path) != expected_hash:
            return False
    except OSError:
        return False

    validation = record.get("validation") or {}
    # A derived PDF candidate is reusable only while both the raw response and
    # the derived PDF still exist and match their recorded hashes.
    if record.get("status") == "DOWNLOADED_CANDIDATE":
        for path_key, hash_key in (("raw_path", "raw_sha256"), ("derived_path", "derived_sha256")):
            value = validation.get(path_key)
            digest = str(validation.get(hash_key) or "")
            candidate_path = _manifest_record_path(value)
            if candidate_path is None or not candidate_path.is_file() or not digest:
                return False
            try:
                if sha256_file(candidate_path) != digest:
                    return False
            except OSError:
                return False
    return True


def find_reusable_manifest_record(records: list[dict[str, Any]] | None,
                                  url: str, kind: str) -> dict[str, Any] | None:
    for record in records or []:
        if record.get("url") != url or record.get("kind") != kind:
            continue
        if manifest_record_is_reusable(record):
            reused = dict(record)
            reused["_resume_reused"] = True
            return reused
    return None


def _manifest_record_key(record: dict[str, Any]) -> tuple[str, str]:
    identity = str(record.get("url") or record.get("path") or "")
    return str(record.get("kind") or "unknown"), identity


def merge_manifest_file_records(previous: list[dict[str, Any]] | None,
                                 current: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge by (kind, URL); never replace an intact prior file with a failure."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for record in previous or []:
        if not isinstance(record, dict):
            continue
        merged[_manifest_record_key(record)] = dict(record)

    for incoming in current:
        if incoming.get("_resume_reused"):
            continue
        record = dict(incoming)
        record.pop("_resume_reused", None)
        key = _manifest_record_key(record)
        old = merged.get(key)
        if old is not None and manifest_record_is_reusable(old):
            # The old verified artifact remains canonical. The newer failed
            # attempt is preserved separately in download_manifest.history.jsonl.
            if not manifest_record_is_reusable(record):
                continue
        merged[key] = record
    return list(merged.values())


def recover_unmapped_attachment_files(letter_dir: Path,
                                       records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Surface attachment files orphaned by older manifest-overwrite behavior.

    No URL is guessed. The record explicitly says the file is present but its
    prior URL association is unavailable in the current manifest.
    """
    attachment_dir = letter_dir / "attachments"
    if not attachment_dir.is_dir():
        return []

    referenced: set[str] = set()
    for record in records:
        for value in (record.get("path"),):
            path = _manifest_record_path(value)
            if path is not None:
                referenced.add(str(path.resolve()))
        validation = record.get("validation") or {}
        for key in ("raw_path", "derived_path", "stored_path"):
            path = _manifest_record_path(validation.get(key))
            if path is not None:
                referenced.add(str(path.resolve()))

    recovered: list[dict[str, Any]] = []
    for path in sorted(p for p in attachment_dir.rglob("*") if p.is_file()):
        resolved = str(path.resolve())
        if resolved in referenced:
            continue
        try:
            digest = sha256_file(path)
            size = path.stat().st_size
            with path.open("rb") as handle:
                prefix = handle.read(1024 * 1024)
            detected = detect_payload(prefix, "").get("detected_type", "unknown")
        except OSError:
            continue
        recovered.append({
            "kind": "orphaned_attachment_file",
            "status": "RECOVERED_UNMAPPED",
            "path": str(path),
            "sha256": digest,
            "bytes": size,
            "validation": {
                "detected_type": detected,
                "validation_status": "EXISTING_FILE_RECOVERED_UNMAPPED",
                "stored_path": str(path),
                "stored_filename": path.name,
                "sha256": digest,
                "note": "Existing attachment file was not referenced by the current manifest. Its historical URL association is not inferred.",
            },
        })
    return recovered

def download_letter(letter: dict[str, Any], letter_dir: Path, timeout: int, download_html: bool, download_delay: float = 3.0, existing_records: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    serial = str((letter.get("_marketSage") or {}).get("letter_serial") or extract_serial(letter))
    letter_type = str(letter.get("LetterType") or letter.get("LetterTypeId") or "")
    if not letter_type:
        # Codal's Url often includes let=...; preserve the URL even when no
        # numeric LetterType field was returned by the API.
        for field in ("Url", "PdfUrl"):
            q = parse_qs(urlparse(str(letter.get(field) or "")).query)
            if q.get("let"):
                letter_type = q["let"][0]
                break

    urls: list[tuple[str, str, str]] = []
    pdf_url = str(letter.get("PdfUrl") or "").strip()
    report_url = str(letter.get("Url") or "").strip()
    attachment_url = str(letter.get("AttachmentUrl") or "").strip()

    if pdf_url:
        urls.append((urljoin(CODAL_ROOT, pdf_url), "main.pdf", "pdf"))
    if report_url:
        report_kind = "attachment_index" if is_attachment_index_url(report_url) else "report_html"
        # An Attachment.aspx URL is a required attachment index even when the
        # optional main report HTML download has been disabled.
        if download_html or report_kind == "attachment_index":
            urls.append((urljoin(CODAL_ROOT, report_url),
                         "attachment_index.html" if report_kind == "attachment_index" else "report.html",
                         report_kind))
    if attachment_url:
        urls.append((urljoin(CODAL_ROOT, attachment_url), "attachment_index.html", "attachment_index"))

    seen_urls: set[str] = set()
    attachment_page: Path | None = None
    for url, name, kind in urls:
        if url in seen_urls:
            continue
        seen_urls.add(url)
        if urlparse(url).hostname not in {"www.codal.ir", "codal.ir"} and kind != "pdf":
            results.append({"kind": kind, "url": url, "status": "SKIPPED_EXTERNAL_HOST"})
            continue
        reusable = find_reusable_manifest_record(existing_records, url, kind)
        if reusable is not None:
            results.append(reusable)
            if kind == "attachment_index":
                attachment_page = _manifest_record_path(reusable.get("path"))
            continue
        target, error, headers, validation = write_download(url, letter_dir, name, timeout, request_interval=download_delay)
        item = {"kind": kind, "url": url, "status": ("DOWNLOADED" if target and validation.get("validation_status") in {"PDF_SIGNATURE_AND_EOF", "SIGNATURE_VALID", "VALID_HTML"} else ("DOWNLOADED_CANDIDATE" if target else "REJECTED_OR_FAILED")), "validation": validation}
        if target:
            item.update({"path": str(target), "sha256": sha256_file(target), "bytes": target.stat().st_size})
            if kind == "attachment_index":
                attachment_page = target
        else:
            item["error"] = error
        results.append(item)

    # The attachment page is preserved verbatim. Resolve relative links against
    # the actual Attachment.aspx URL (not the site root), and inspect both HTML
    # attributes and inline JS for explicit file/download routes.
    if attachment_page and attachment_page.suffix.lower() in {".html", ".htm"}:
        try:
            page_text = attachment_page.read_text(encoding="utf-8", errors="replace")
            attachment_base_url = next(
                (url for url, _name, kind in urls if kind == "attachment_index"),
                CODAL_ROOT,
            )
            attachment_urls: list[str] = []
            for href in extract_candidate_file_urls(page_text):
                absolute = urljoin(attachment_base_url, href)
                host = (urlparse(absolute).hostname or "").lower()
                if host not in {"www.codal.ir", "codal.ir"}:
                    continue
                if not likely_file_link(absolute):
                    continue
                if "decision.aspx" in absolute.lower() or is_attachment_index_url(absolute) or absolute in seen_urls:
                    continue
                seen_urls.add(absolute)
                attachment_urls.append(absolute)

            if not attachment_urls:
                results.append({
                    "kind": "attachment_parse",
                    "status": "NO_FILE_LINKS_FOUND",
                    "attachment_index_url": attachment_base_url,
                    "candidate_count": 0,
                    "note": "No explicit Codal file/download URLs were found in the attachment page HTML or inline JavaScript; this does not prove that the letter has no attachments.",
                })

            for idx, url in enumerate(attachment_urls, 1):
                reusable = find_reusable_manifest_record(existing_records, url, "attachment")
                if reusable is not None:
                    results.append(reusable)
                    continue
                target, error, _headers, validation = write_download(
                    url, letter_dir / "attachments", f"attachment-{idx:02d}.bin", timeout,
                    request_interval=download_delay
                )
                item = {"kind": "attachment", "url": url, "status": ("DOWNLOADED" if target and validation.get("validation_status") in {"SIGNATURE_VALID", "PDF_SIGNATURE_AND_EOF", "VALID_HTML"} else ("DOWNLOADED_CANDIDATE" if target else "REJECTED_OR_FAILED")), "validation": validation}
                if target:
                    item.update({"path": str(target), "sha256": sha256_file(target), "bytes": target.stat().st_size})
                else:
                    item["error"] = error
                results.append(item)
        except (OSError, UnicodeError) as exc:
            results.append({"kind": "attachment_parse", "status": "FAILED", "error": str(exc)})
    return results


def collect_symbol(symbol_info: dict[str, str], args: argparse.Namespace) -> dict[str, Any]:
    symbol = symbol_info["symbol"]
    symbol_dir = Path(args.output_root) / safe_component(symbol)
    run_dir = symbol_dir / "runs" / safe_component(args.run_id)
    pages_root = run_dir / "api_pages"
    letters_root = run_dir / "letters"
    run_dir.mkdir(parents=True, exist_ok=True)

    state_path = run_dir / "progress.json"
    run_manifest_path = run_dir / "manifest.json"
    index_path = run_dir / "letters.jsonl"
    errors_path = run_dir / "errors.jsonl"

    state = read_json_file(state_path, {"query_progress": {}, "created_utc": utc_now()})
    discovered: dict[str, dict[str, Any]] = {}

    # Rehydrate the index from immutable page responses so a resumed run does
    # not depend on an in-memory state from the previous invocation.
    if pages_root.exists():
        for page_file in sorted(pages_root.glob("*/*.json")):
            try:
                envelope = json.loads(page_file.read_text(encoding="utf-8"))
                query_id = envelope.get("query_id", page_file.parent.name)
                for letter in envelope.get("letters", []):
                    key = letter_key(letter)
                    incoming = normalize_letter(letter, query_id)
                    discovered[key] = merge_letter(discovered[key], incoming, query_id) if key in discovered else incoming
            except Exception as exc:
                append_jsonl(errors_path, {"time_utc": utc_now(), "stage": "rehydrate", "file": str(page_file), "error": str(exc)})

    request_count = 0
    status = "COMPLETED"
    stopped_reason = ""
    last_search_time = 0.0

    query_plan = select_query_plan(args)
    explicit_query_ids = (
        {item["id"] for item in query_plan}
        if str(getattr(args, "query_ids", "") or "").strip()
        else None
    )

    for query in query_plan:
        query_id = query["id"]
        qstate = state.setdefault("query_progress", {}).setdefault(query_id, {"next_page": 1, "completed": False})
        if qstate.get("completed"):
            continue
        page = int(qstate.get("next_page", 1))
        while True:
            page_file = pages_root / safe_component(query_id) / f"page-{page:05d}.json"
            if page_file.exists():
                envelope = json.loads(page_file.read_text(encoding="utf-8"))
                letters = envelope.get("letters", [])
                total = envelope.get("total")
                response_format = envelope.get("response_format", "cached")
            else:
                if getattr(args, "_requests_used", 0) >= args.max_search_requests:
                    status = "PAUSED_REQUEST_BUDGET"
                    stopped_reason = f"Reached global --max-search-requests={args.max_search_requests} for this invocation"
                    break
                elapsed = time.monotonic() - last_search_time
                if last_search_time and elapsed < args.delay:
                    time.sleep(args.delay - elapsed)
                params = query_parameters(symbol, query, page)
                url = api_url(params)
                request_count += 1
                args._requests_used = getattr(args, "_requests_used", 0) + 1
                try:
                    body, headers, http_status = http_get(url, timeout=args.timeout)
                    last_search_time = time.monotonic()
                    letters, total, response_format = parse_search_response(body, headers.get("content-type", ""))
                    raw_page_file = page_file.with_suffix(".response.bin")
                    if not raw_page_file.exists():
                        raw_page_file.parent.mkdir(parents=True, exist_ok=True)
                        raw_page_file.write_bytes(body)
                    envelope = {
                        "fetched_utc": utc_now(),
                        "symbol": symbol,
                        "query_id": query_id,
                        "page": page,
                        "request_url": url,
                        "http_status": http_status,
                        "content_type": headers.get("content-type", ""),
                        "response_format": response_format,
                        "total": total,
                        "letters": letters,
                        "raw_response_file": str(raw_page_file),
                        "raw_response_sha256": sha256_bytes(body),
                    }
                    json_write_atomic(page_file, envelope)
                except HTTPError as exc:
                    last_search_time = time.monotonic()
                    status = "PAUSED_RATE_LIMIT" if exc.code == 429 else "FAILED_HTTP"
                    stopped_reason = f"Codal search API returned HTTP {exc.code}; checkpoint kept at {query_id} page {page}"
                    append_jsonl(errors_path, {"time_utc": utc_now(), "stage": "search", "symbol": symbol, "query_id": query_id, "page": page, "error": stopped_reason, "retry_after": exc.headers.get("Retry-After") if exc.headers else None})
                    break
                except (URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
                    last_search_time = time.monotonic()
                    status = "PAUSED_NETWORK_OR_PARSE_ERROR"
                    stopped_reason = f"{type(exc).__name__}: {exc}; checkpoint kept at {query_id} page {page}"
                    append_jsonl(errors_path, {"time_utc": utc_now(), "stage": "search", "symbol": symbol, "query_id": query_id, "page": page, "error": stopped_reason})
                    break

            for letter in letters:
                key = letter_key(letter)
                incoming = normalize_letter(letter, query_id)
                discovered[key] = merge_letter(discovered[key], incoming, query_id) if key in discovered else incoming

            total_int = int(total) if total is not None else None
            qstate["last_page_seen"] = page
            qstate["total"] = total_int
            qstate["last_page_count"] = len(letters)
            qstate["completed_pages"] = sorted(set(qstate.get("completed_pages", []) + [page]))

            if not letters:
                qstate["completed"] = True
                qstate["next_page"] = page
                break
            if total_int is not None:
                page_count = max(1, math.ceil(total_int / PAGE_SIZE))
                if page >= page_count:
                    qstate["completed"] = True
                    qstate["next_page"] = page + 1
                    break
            elif len(letters) < PAGE_SIZE:
                qstate["completed"] = True
                qstate["next_page"] = page + 1
                break

            page += 1
            qstate["next_page"] = page
            json_write_atomic(state_path, state)
        json_write_atomic(state_path, state)
        if status != "COMPLETED":
            break

    # Download discovered primary reports and linked attachments, including
    # those discovered before a request-budget pause.
    download_count = 0  # letters with at least one saved download/candidate
    letters_processed_count = 0  # all eligible letters visited, including verified resume reuses
    letters_with_new_attempts_count = 0  # enforces --download-limit without starving later pages
    file_records: list[dict[str, Any]] = []
    for key, letter in sorted(discovered.items(), key=lambda item: str(item[0])):
        if not letter_matches_query_filter(letter, explicit_query_ids):
            continue
        tracing = str(letter.get("TracingNo") or key)
        title = safe_component(str(letter.get("Title") or "untitled"), fallback="untitled", limit=90)
        letter_dir = letters_root / safe_component(tracing, limit=60) / title
        letter_dir.mkdir(parents=True, exist_ok=True)

        meta_path = letter_dir / "metadata.json"
        if not meta_path.exists():
            json_write_atomic(meta_path, letter)
        else:
            # Metadata snapshots are immutable in a run. A changed snapshot is
            # kept beside the original instead of overwriting evidence.
            current = json.loads(meta_path.read_text(encoding="utf-8"))
            if current != letter:
                digest = sha256_bytes(json.dumps(letter, ensure_ascii=False, sort_keys=True).encode())[:12]
                versioned = letter_dir / f"metadata.{digest}.json"
                if not versioned.exists():
                    json_write_atomic(versioned, letter)

        if args.dry_run:
            continue
        if download_limit_reached(args.download_limit, letters_with_new_attempts_count):
            break
        try:
            letter_manifest_path = letter_dir / "download_manifest.json"
            existing_manifest: dict[str, Any] = {}
            if letter_manifest_path.exists():
                try:
                    existing_manifest = json.loads(letter_manifest_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    raise RuntimeError(
                        f"Existing manifest is unreadable; refusing to overwrite it: {letter_manifest_path}: {exc}"
                    ) from exc
                if not isinstance(existing_manifest, dict) or not isinstance(existing_manifest.get("files", []), list):
                    raise RuntimeError(f"Existing manifest has an invalid structure; refusing to overwrite it: {letter_manifest_path}")

            existing_records = existing_manifest.get("files", [])
            downloads = download_letter(
                letter, letter_dir, args.timeout,
                download_html=not args.no_report_html,
                download_delay=args.download_delay,
                existing_records=existing_records,
            )
            letters_processed_count += 1
            new_attempts = [record for record in downloads if not record.get("_resume_reused")]
            reused_count = len(downloads) - len(new_attempts)
            if new_attempts:
                letters_with_new_attempts_count += 1
            if any(record.get("path") and record.get("status") in {"DOWNLOADED", "DOWNLOADED_CANDIDATE"}
                   for record in new_attempts):
                download_count += 1

            for record in new_attempts:
                record.update({"symbol": symbol, "tracing_no": tracing, "title": str(letter.get("Title") or "")})
                file_records.append(record)

            # Preserve a durable attempt log; failed retries cannot erase earlier success.
            history_path = letter_dir / "download_manifest.history.jsonl"
            for record in new_attempts:
                append_jsonl(history_path, {
                    "event": "download_attempt",
                    "event_utc": utc_now(),
                    "symbol": symbol,
                    "tracing_no": tracing,
                    "record": record,
                })

            merged_files = merge_manifest_file_records(existing_records, downloads)
            recovered_orphans = recover_unmapped_attachment_files(letter_dir, merged_files)
            if recovered_orphans:
                merged_files.extend(recovered_orphans)

            json_write_atomic(letter_manifest_path, {
                "symbol": symbol,
                "tracing_no": tracing,
                "title": str(letter.get("Title") or ""),
                "downloaded_utc": utc_now(),
                "files": merged_files,
                "history_file": str(history_path) if history_path.exists() else existing_manifest.get("history_file"),
                "resume_reused_records_this_invocation": reused_count,
                "new_attempt_records_this_invocation": len(new_attempts),
            })
        except Exception as exc:
            append_jsonl(errors_path, {"time_utc": utc_now(), "stage": "download", "symbol": symbol, "tracing_no": tracing, "error": str(exc)})

    # Rebuild a deterministic line-delimited metadata index.
    index_path.parent.mkdir(parents=True, exist_ok=True)
    with index_path.open("w", encoding="utf-8") as f:
        for key in sorted(discovered):
            f.write(json.dumps(discovered[key], ensure_ascii=False, sort_keys=True) + "\n")

    summary = {
        "script_version": VERSION,
        "download_validation_schema": "2.0",
        "created_or_updated_utc": utc_now(),
        "symbol": symbol,
        "company_name": symbol_info.get("company_name", ""),
        "ins_code_reference_only": symbol_info.get("ins_code", ""),
        "scope": args.scope,
        "query_plan": query_plan,
        "query_ids_filter": sorted(explicit_query_ids) if explicit_query_ids is not None else None,
        "status": status,
        "stopped_reason": stopped_reason,
        "search_requests_this_invocation": request_count,
        "max_search_requests": args.max_search_requests,
        "discovered_unique_letters": len(discovered),
        "letters_downloaded_this_invocation": download_count,
        "letters_processed_this_invocation": letters_processed_count,
        "letters_with_new_download_attempts_this_invocation": letters_with_new_attempts_count,
        "file_records_this_invocation": len(file_records),
        "query_progress": state.get("query_progress", {}),
        "output_directory": str(run_dir),
        "important_limitations": [
            "Codal search API is undocumented and can change.",
            "A0/PA/SC are TSETMC datasets and are not downloaded by this Codal script.",
            "Codal-listed universe is not proof of an active ordinary share unless cross-checked with TSETMC.",
            "A downloaded disclosure is raw evidence, not an accepted legal event classification or approved adjustment factor.",
        ],
    }
    json_write_atomic(run_manifest_path, summary)
    json_write_atomic(state_path, state)
    return summary


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Resumable Codal corporate-action evidence downloader")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--symbols", help="Comma-separated symbols, e.g. پارسیان,وغدیر")
    g.add_argument("--symbols-file", help="CSV (symbol,company_name,ins_code) or one-symbol-per-line file")
    g.add_argument("--all-listed", action="store_true", help="Discover preliminary listed universe from Codal v1/companies (includes funds/inactive entities; cross-check required)")
    p.add_argument("--scope", choices=("corporate-actions", "all"), default="corporate-actions",
                   help="corporate-actions: categories 2,6,7 + dividend schedules; all: every Codal letter")
    p.add_argument("--query-ids", default="",
                   help="Optional comma-separated subset of corporate-action query ids; when set, only matching discovered letters are downloaded")
    p.add_argument("--output-root", default=str(DEFAULT_OUTPUT))
    p.add_argument("--run-id", default="codal-corporate-actions-v1", help="Reuse same run-id to resume; use a new id for a fresh immutable run")
    p.add_argument("--delay", type=float, default=3.0, help="Minimum seconds between search API requests")
    p.add_argument("--download-delay", type=float, default=3.0, help="Minimum seconds between file-download HTTP requests, including retries")
    p.add_argument("--max-search-requests", type=int, default=20, help="Global budget across all symbols per invocation; rerun with same run-id to continue")
    p.add_argument("--download-limit", type=int, default=0, help="Optional max letters to download per symbol in this invocation; 0=all discovered")
    p.add_argument("--timeout", type=int, default=45)
    p.add_argument("--no-report-html", action="store_true", help="Do not download main report HTML; PDF and attachment index are still attempted")
    p.add_argument("--dry-run", action="store_true", help="Search and save metadata only; do not download report files")
    return p


def main() -> int:
    args = build_parser().parse_args()
    if args.download_delay < 0:
        raise SystemExit("--download-delay must be >= 0")
    if args.delay < 0 or args.max_search_requests < 1 or args.timeout < 1:
        print("ERROR: delay must be >=0, max-search-requests and timeout must be positive", file=sys.stderr)
        return 2
    try:
        symbols = load_symbols(args, args.timeout)
    except Exception as exc:
        print(f"ERROR loading symbol universe: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if not symbols:
        print("No symbols found.", file=sys.stderr)
        return 2

    print(f"Codal collector v{VERSION} | symbols={len(symbols)} | scope={args.scope}")
    print(f"Output root: {args.output_root}")
    print("Search API requests are throttled; on HTTP 429 the script saves progress and stops safely.")
    print(f"Global request budget for this invocation: {args.max_search_requests}")
    args._requests_used = 0

    failures = 0
    for idx, item in enumerate(symbols, 1):
        print(f"\n[{idx}/{len(symbols)}] {item['symbol']}", flush=True)
        try:
            summary = collect_symbol(item, args)
            print(f"  status: {summary['status']}")
            print(f"  unique letters: {summary['discovered_unique_letters']}")
            print(f"  downloads this run: {summary['letters_downloaded_this_invocation']}")
            print(f"  requests this run: {summary['search_requests_this_invocation']}")
            print(f"  output: {summary['output_directory']}")
            if summary["stopped_reason"]:
                print(f"  note: {summary['stopped_reason']}")
            if summary["status"] not in {"COMPLETED", "PAUSED_REQUEST_BUDGET"}:
                failures += 1
        except Exception as exc:
            failures += 1
            print(f"  ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
    print(f"\nFinished. symbols={len(symbols)} failures={failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
