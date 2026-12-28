#!/usr/bin/env python3
"""Fetch official TSETMC A0/A1 Foolad history into a NEW staging directory.

Handles gzip-compressed HTTP bodies (including servers that omit or misstate
Content-Encoding), preserves transport bytes, and writes normalized CSVs.
Never overwrites an existing output directory or source file.
"""
from __future__ import annotations
import argparse
import csv
import gzip
import hashlib
import json
import sys
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

INS_CODE = '46348559193224090'
BASE = 'https://members.tsetmc.com/tsev2/chart/data/Financial.aspx?i={ins}&t=ph&a={adjusted}'
LAST_DAY = 'https://service.tsetmc.com/tsev2/data/TseClient2.aspx?t=LastPossibleDeven'
FIELDS = ['date', 'high', 'low', 'open', 'last', 'volume', 'close']
HEADERS = {
    'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36',
    'Referer': 'https://www.tsetmc.com/',
    # Request plain text where possible. We still inspect magic bytes because
    # some edge/CDN responses may be gzip despite this header.
    'Accept-Encoding': 'identity',
    'Connection': 'close',
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def decode_transport(raw: bytes, headers: dict[str, str] | None = None) -> tuple[bytes, list[str]]:
    """Return decoded payload and decompression notes; tolerate gzip by magic."""
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    data = raw
    notes: list[str] = []
    # Decode based primarily on the byte signature, not just HTTP headers.
    # A few TSETMC/CDN responses can have a gzip body even where the header is
    # missing or not useful.
    for _ in range(3):
        if data.startswith(b'\x1f\x8b'):
            data = gzip.decompress(data)
            notes.append('gzip_magic')
            continue
        encoding = headers.get('content-encoding', '').lower()
        if encoding == 'deflate' and len(data) >= 2:
            try:
                data = zlib.decompress(data)
                notes.append('http_deflate')
            except zlib.error:
                # Some servers send raw DEFLATE streams.
                data = zlib.decompress(data, -zlib.MAX_WBITS)
                notes.append('raw_deflate')
            headers.pop('content-encoding', None)
            continue
        break
    return data, notes


def get(url: str, timeout: int, retries: int) -> tuple[bytes, dict[str, str]]:
    last = None
    for n in range(retries + 1):
        try:
            req = Request(url, headers=HEADERS)
            with urlopen(req, timeout=timeout) as r:
                body = r.read()
                status = getattr(r, 'status', 200)
                if status != 200:
                    raise RuntimeError(f'HTTP {status}: {url}')
                return body, dict(r.headers.items())
        except Exception as e:
            last = e
            if n < retries:
                time.sleep(min(2 ** n, 8))
    raise RuntimeError(f'Failed to fetch {url}: {last}')


def parse(raw: bytes) -> list[list[object]]:
    txt = raw.decode('utf-8-sig', errors='strict').strip()
    if not txt or '<html' in txt[:500].lower() or '<!doctype' in txt[:500].lower():
        raise ValueError('Empty/HTML response; refusing to parse as price CSV')
    out: list[list[object]] = []
    for rec in txt.replace('\r', '').replace('\n', '').split(';'):
        rec = rec.strip()
        if not rec:
            continue
        parts = [x.strip() for x in rec.split(',')]
        if len(parts) != 7:
            raise ValueError(f'Expected 7 fields, got {len(parts)}: {rec[:120]}')
        date = parts[0]
        if len(date) != 8 or not date.isdigit():
            raise ValueError(f'Invalid YYYYMMDD date: {date}')
        row: list[object] = [f'{date[:4]}-{date[4:6]}-{date[6:8]}']
        try:
            row.extend(int(x) for x in parts[1:])
        except ValueError as e:
            raise ValueError(f'Non-integer numeric field on {date}: {rec[:120]}') from e
        out.append(row)
    if not out:
        raise ValueError('No rows parsed')
    seen: set[str] = set()
    dates: list[str] = []
    for row in out:
        date = str(row[0])
        if date in seen:
            raise ValueError(f'Duplicate date: {date}')
        seen.add(date)
        dates.append(date)
    if dates != sorted(dates):
        raise ValueError('Rows are not sorted ascending; refusing to reorder silently')
    return out


def write_csv(path: Path, rows: list[list[object]]) -> None:
    with path.open('x', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(rows)


def fetch_series(label: str, adjusted: int, out: Path, timeout: int, retries: int) -> tuple[list[list[object]], dict]:
    url = BASE.format(ins=INS_CODE, adjusted=adjusted)
    raw, response_headers = get(url, timeout, retries)
    decoded, decode_notes = decode_transport(raw, response_headers)
    # Keep original network bytes byte-for-byte, not text-decoded bytes.
    raw_path = out / f'official_{label}_transport_raw.bin'
    raw_path.write_bytes(raw)
    decoded_path = out / f'official_{label}_decoded_payload.txt'
    decoded_path.write_bytes(decoded)
    rows = parse(decoded)
    csv_path = out / f'official_{label}.csv'
    write_csv(csv_path, rows)
    return rows, {
        'url': url,
        'http_content_type': response_headers.get('Content-Type') or response_headers.get('content-type'),
        'http_content_encoding': response_headers.get('Content-Encoding') or response_headers.get('content-encoding'),
        'transport_bytes': len(raw),
        'decoded_bytes': len(decoded),
        'decompression': decode_notes,
        'rows': len(rows),
        'first_date': rows[0][0],
        'last_date': rows[-1][0],
        'transport_sha256': sha(raw),
        'decoded_sha256': sha(decoded),
        'csv_sha256': sha(csv_path.read_bytes()),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True, help='New output directory; must not already exist')
    ap.add_argument('--timeout', type=int, default=40)
    ap.add_argument('--retries', type=int, default=3)
    args = ap.parse_args()
    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=False)
    meta = {
        'symbol': 'فولاد', 'insCode': INS_CODE,
        'retrieved_at_utc': datetime.now(timezone.utc).isoformat(),
        'sources': {}, 'status': 'STARTED',
        'script': Path(__file__).name,
    }
    try:
        results: dict[str, list[list[object]]] = {}
        for label, adjusted in [('A0', 0), ('A1', 1)]:
            rows, source_meta = fetch_series(label, adjusted, out, args.timeout, args.retries)
            results[label] = rows
            meta['sources'][label] = source_meta
        d0 = [str(r[0]) for r in results['A0']]
        d1 = [str(r[0]) for r in results['A1']]
        if d0 != d1:
            raise RuntimeError('A0 and A1 date sets/order differ; no release')
        meta['date_set_exact_match'] = True
        meta['common_rows'] = len(d0)
        try:
            raw_last, last_headers = get(LAST_DAY, args.timeout, args.retries)
            decoded_last, notes = decode_transport(raw_last, last_headers)
            (out / 'last_possible_trading_day_transport_raw.bin').write_bytes(raw_last)
            (out / 'last_possible_trading_day_decoded.txt').write_bytes(decoded_last)
            meta['last_possible_trading_day_endpoint'] = {
                'url': LAST_DAY,
                'response': decoded_last.decode('utf-8-sig', errors='replace').strip(),
                'decompression': notes,
                'transport_sha256': sha(raw_last),
                'decoded_sha256': sha(decoded_last),
            }
        except Exception as e:
            meta['last_possible_trading_day_endpoint'] = {'status': 'UNAVAILABLE', 'error': str(e)}
        meta['status'] = 'FETCHED_AND_VALIDATED'
        (out / 'refresh_manifest.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(meta, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:
        meta['status'] = 'FAILED_NO_RELEASE'
        meta['error'] = str(e)
        (out / 'refresh_manifest.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(meta, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
