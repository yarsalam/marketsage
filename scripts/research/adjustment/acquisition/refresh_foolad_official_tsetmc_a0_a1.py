#!/usr/bin/env python3
"""Fetch official TSETMC A0/A1 history for Foolad into a NEW staging directory.

A0 = unadjusted chart history (a=0); A1 = adjusted chart history (a=1).
This script never overwrites an existing file. It stores raw response bodies,
normalized CSVs, SHA-256 hashes, and validates exact date-set equality.
"""
from __future__ import annotations
import argparse, csv, hashlib, json, sys, time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

INS_CODE='46348559193224090'
BASE='https://members.tsetmc.com/tsev2/chart/data/Financial.aspx?i={ins}&t=ph&a={adjusted}'
LAST_DAY='https://service.tsetmc.com/tsev2/data/TseClient2.aspx?t=LastPossibleDeven'
FIELDS=['date','high','low','open','last','volume','close']
HEADERS={'User-Agent':'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36','Referer':'https://www.tsetmc.com/'}

def sha(b): return hashlib.sha256(b).hexdigest()
def get(url, timeout, retries):
    last=None
    for n in range(retries+1):
        try:
            req=Request(url,headers=HEADERS)
            with urlopen(req,timeout=timeout) as r:
                body=r.read()
                if r.status!=200: raise RuntimeError(f'HTTP {r.status}: {url}')
                return body
        except Exception as e:
            last=e
            if n<retries: time.sleep(min(2**n,8))
    raise RuntimeError(f'Failed to fetch {url}: {last}')

def parse(raw):
    txt=raw.decode('utf-8-sig',errors='strict').strip()
    if not txt or '<html' in txt[:500].lower(): raise ValueError('Empty/HTML response; refusing to parse as price CSV')
    out=[]
    for rec in txt.replace('\r','').replace('\n','').split(';'):
        rec=rec.strip()
        if not rec: continue
        parts=[x.strip() for x in rec.split(',')]
        if len(parts)!=7: raise ValueError(f'Expected 7 fields, got {len(parts)}: {rec[:120]}')
        date=parts[0]
        if len(date)!=8 or not date.isdigit(): raise ValueError(f'Invalid YYYYMMDD date: {date}')
        row=[f'{date[:4]}-{date[4:6]}-{date[6:8]}']
        for x in parts[1:]: row.append(int(x))
        out.append(row)
    if not out: raise ValueError('No rows parsed')
    seen=set(); dates=[]
    for row in out:
        if row[0] in seen: raise ValueError(f'Duplicate date: {row[0]}')
        seen.add(row[0]); dates.append(row[0])
    if dates!=sorted(dates): raise ValueError('Rows are not sorted ascending; refusing to reorder silently')
    return out

def write_csv(path, rows):
    with path.open('x',newline='',encoding='utf-8') as f:
        w=csv.writer(f); w.writerow(FIELDS); w.writerows(rows)

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--out',required=True,help='New output directory; must not already exist')
    ap.add_argument('--timeout',type=int,default=30)
    ap.add_argument('--retries',type=int,default=3)
    args=ap.parse_args()
    out=Path(args.out).expanduser().resolve()
    out.mkdir(parents=True,exist_ok=False)
    meta={'symbol':'فولاد','insCode':INS_CODE,'retrieved_at_utc':datetime.now(timezone.utc).isoformat(),'sources':{},'status':'STARTED'}
    try:
        results={}
        for label,a in [('A0',0),('A1',1)]:
            url=BASE.format(ins=INS_CODE,adjusted=a)
            raw=get(url,args.timeout,args.retries)
            (out/f'official_{label}_raw.txt').write_bytes(raw)
            rows=parse(raw)
            write_csv(out/f'official_{label}.csv',rows)
            results[label]=rows
            meta['sources'][label]={'url':url,'rows':len(rows),'first_date':rows[0][0],'last_date':rows[-1][0],
                                     'raw_sha256':sha(raw),'csv_sha256':sha((out/f'official_{label}.csv').read_bytes())}
        d0=[r[0] for r in results['A0']]; d1=[r[0] for r in results['A1']]
        if d0!=d1: raise RuntimeError('A0 and A1 date sets/order differ; no release')
        meta['date_set_exact_match']=True
        meta['common_rows']=len(d0)
        try:
            b=get(LAST_DAY,args.timeout,args.retries)
            (out/'last_possible_trading_day_raw.txt').write_bytes(b)
            meta['last_possible_trading_day_endpoint']={'url':LAST_DAY,'response':b.decode('utf-8-sig',errors='replace').strip(),'sha256':sha(b)}
        except Exception as e:
            meta['last_possible_trading_day_endpoint']={'status':'UNAVAILABLE','error':str(e)}
        meta['status']='FETCHED_AND_VALIDATED'
        (out/'refresh_manifest.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(meta,ensure_ascii=False,indent=2))
        return 0
    except Exception as e:
        meta['status']='FAILED_NO_RELEASE'; meta['error']=str(e)
        (out/'refresh_manifest.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(meta,ensure_ascii=False,indent=2),file=sys.stderr)
        return 2
if __name__=='__main__': raise SystemExit(main())
