#!/usr/bin/env python3
"""Six-point, offline-only forensic audit for Foolad (TSETMC).

The script verifies the registered evidence archive, audits its candidate/event
ledger, and optionally compares the existing immutable a=0/a=1 gzip responses
and an official exchange-session calendar. It performs no network requests,
never writes to inputs, never infers or applies adjustment factors, and never
approves data for scoring/backtesting.

Required: --archive <marketsage-three-symbols-review.zip>
Optional: --a0 <existing a0.raw gzip response>
          --a1 <existing a1.raw gzip response>
          --calendar <CSV/plain-text official trading dates>
          --out-dir <new output directory>
"""
from __future__ import annotations
import argparse, csv, gzip, hashlib, io, json, math, statistics
from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, getcontext
from pathlib import Path
from zipfile import ZipFile

WORK_ID = "MS-FOOLAD-SIX-POINT-OFFLINE-AUDIT-20261120-01"
EXPECTED_ARCHIVE_SHA256 = "81c4e831fcc3fd4fe7767f71f58c57b40bbf2b5bd9cd12ba241ae4513551baea"
EXPECTED_MEMBERS = {
    "three_symbols_adjustment_manifest.json": "65658b218332b694ae690287946b229627b19b2f4fd70e7a76da64ac2094c4b4",
    "three_symbols_adjustment_event_ledger.csv": "0f251fcf97714ee65a885f53b036b53f1d3668e5d2fbccc9dc0613422dc894fe",
    "foolad_combined_total_return_adjusted_candidate.csv": "97c600e4470de55a23d0df3691c274d911c020bdf0dfcedaf443bfc300554d41",
    "raw_provider_snapshots/foolad_price_adjust_raw.json": "29d25461c61306fc716e44dedb0e98200cf1159de4f17eeb18667741df6263ae",
    "raw_provider_snapshots/foolad_share_change_raw.json": "1b389841c646f4c7f03dc9a953280b476453dd0918d273f0c13d13fa716de063",
}
CHART_FIELDS = ["date", "pmax", "pmin", "pf", "pl", "tvol", "pc"]
CANDIDATE_MAP = {"pmax":"high_raw", "pmin":"low_raw", "pf":"open_raw", "pl":"last_raw", "tvol":"volume_raw", "pc":"close_raw"}
getcontext().prec = 60

def sha(b: bytes) -> str: return hashlib.sha256(b).hexdigest()
def dec(v):
    try:
        x = Decimal(str(v).strip())
        return x if x.is_finite() else None
    except (InvalidOperation, ValueError, TypeError): return None

def parse_date(v):
    s = str(v or "").strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d"):
        try: return datetime.strptime(s, fmt).date()
        except ValueError: pass
    return None

def read_chart(path: Path):
    """Read TSETMC chart data: seven comma-separated fields per semicolon record.

    The provider's decoded response is commonly one physical line whose records
    are separated by semicolons. Also accept ordinary newline-delimited CSV for
    archived derivatives. Never silently treat a whole semicolon stream as one
    malformed CSV row.
    """
    raw = path.read_bytes()
    payload = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
    text = payload.decode("utf-8-sig")
    delimiter = "semicolon_records" if ";" in text else "newline_records"
    records = text.split(";") if delimiter == "semicolon_records" else text.splitlines()
    out, invalid, duplicates = {}, 0, 0
    for record in records:
        if not record.strip():
            continue
        parsed = list(csv.reader([record]))
        if not parsed:
            continue
        row = parsed[0]
        if not row or all(not str(x).strip() for x in row):
            continue
        if len(row) != 7:
            invalid += 1
            continue
        d = parse_date(row[0])
        vals = {k: dec(v) for k, v in zip(CHART_FIELDS[1:], row[1:])}
        if d is None or any(v is None for v in vals.values()):
            invalid += 1
            continue
        if d in out:
            duplicates += 1
            continue
        out[d] = vals
    dates = sorted(out)
    if not dates:
        raise ValueError(
            f"No valid seven-field chart rows parsed from {path}; "
            f"detected_format={delimiter}, invalid_records={invalid}"
        )
    return {"rows":out,"summary":{"raw_bytes":len(raw),"decoded_bytes":len(payload),"decoded_sha256":sha(payload),"record_format":delimiter,"valid_rows":len(out),"invalid_rows":invalid,"duplicate_dates":duplicates,"first_date":dates[0].isoformat(),"last_date":dates[-1].isoformat()}}

def read_calendar(path: Path):
    text = path.read_text(encoding="utf-8-sig")
    dates=set()
    try:
        rows=list(csv.DictReader(io.StringIO(text)))
        if rows:
            key=next((k for k in rows[0] if k.lower() in {"date","trade_date","session_date","trading_date"}),None)
            if key:
                for r in rows:
                    d=parse_date(r.get(key))
                    if d: dates.add(d)
    except csv.Error: pass
    if not dates:
        for line in text.splitlines():
            d=parse_date(line.strip().split(",")[0])
            if d: dates.add(d)
    if not dates: raise ValueError("No parseable dates in calendar file")
    return dates

def load_archive(path: Path):
    raw=path.read_bytes(); archive_hash=sha(raw)
    if archive_hash != EXPECTED_ARCHIVE_SHA256:
        raise SystemExit(f"FAIL_CLOSED: archive SHA-256 mismatch: {archive_hash}")
    with ZipFile(path) as z:
        names=set(z.namelist()); missing=set(EXPECTED_MEMBERS)-names
        if missing: raise SystemExit(f"FAIL_CLOSED: missing registered archive members: {sorted(missing)}")
        member_hashes={n:sha(z.read(n)) for n in EXPECTED_MEMBERS}
        bad={n:(EXPECTED_MEMBERS[n],member_hashes[n]) for n in EXPECTED_MEMBERS if member_hashes[n]!=EXPECTED_MEMBERS[n]}
        if bad: raise SystemExit(f"FAIL_CLOSED: inner member hash mismatch: {bad}")
        manifest=json.loads(z.read("three_symbols_adjustment_manifest.json"))
        candidate=list(csv.DictReader(io.StringIO(z.read("foolad_combined_total_return_adjusted_candidate.csv").decode("utf-8-sig"))))
        events=list(csv.DictReader(io.StringIO(z.read("three_symbols_adjustment_event_ledger.csv").decode("utf-8-sig"))))
        events=[e for e in events if e.get("symbol")=="فولاد"]
        price=json.loads(z.read("raw_provider_snapshots/foolad_price_adjust_raw.json"))
        share=json.loads(z.read("raw_provider_snapshots/foolad_share_change_raw.json"))
    return archive_hash,member_hashes,manifest,candidate,events,price,share

def candidate_audit(rows, events, price_raw, share_raw):
    dates=[parse_date(r["date"]) for r in rows]
    if any(d is None for d in dates): raise ValueError("Candidate contains invalid dates")
    if dates != sorted(dates) or len(set(dates)) != len(dates): raise ValueError("Candidate dates are not sorted/unique")
    bydate={d:r for d,r in zip(dates,rows)}
    price=[e for e in events if e.get("event_type")=="price_adjust_total_return"]
    share=[e for e in events if e.get("event_type")=="capital_change_share_ratio"]
    overlaps=[]; standalone=[]
    for sh in share:
        sd=parse_date(sh["event_date"]); near=[]
        for pr in price:
            pd=parse_date(pr["event_date"]); delta=abs((pd-sd).days)
            if delta<=7:
                sr,prr=dec(sh["ratio"]),dec(pr["ratio"])
                mismatch=float(abs(sr/prr-1)*100) if sr and prr else None
                near.append({"price_event_date":pr["event_date"],"calendar_day_distance":delta,"price_ratio":pr["ratio"],"share_ratio":sh["ratio"],"relative_ratio_difference_pct":mismatch})
        if near:
            overlaps.append({"share_event_date":sh["event_date"],"share_ratio":sh["ratio"],"decision":sh["decision"],"near_price_events":near,"multiple_price_candidates":len(near)>1})
        else: standalone.append({"share_event_date":sh["event_date"],"share_ratio":sh["ratio"],"decision":sh["decision"]})
    # Exact decimal arithmetic check and OHLC invariance.
    arithmetic_mismatches=0; max_error=Decimal(0); raw_bad=set(); adj_bad=set(); zero_volume=0
    for r in rows:
        raw,adj,factor=dec(r["close_raw"]),dec(r["close_adjusted"]),dec(r["adjustment_factor"])
        if raw is None or adj is None or factor is None: arithmetic_mismatches+=1; continue
        err=abs(adj-raw*factor); max_error=max(max_error,err)
        if err>Decimal("1e-30"): arithmetic_mismatches+=1
        if dec(r["volume_raw"])==0: zero_volume+=1
        for prefix,target in (("raw",raw_bad),("adjusted",adj_bad)):
            lo,hi,cl=dec(r[f"low_{prefix}" ]),dec(r[f"high_{prefix}" ]),dec(r[f"close_{prefix}"])
            if lo is not None and hi is not None and cl is not None and (hi<lo or cl<lo or cl>hi): target.add(r["date"])
    # Candidate factor product: 23 price ratios + only share rows marked applied.
    product=Decimal(1)
    for e in price: product*=dec(e["ratio"])
    for e in share:
        if e.get("decision")=="applied": product*=dec(e["ratio"])
    first_factor=dec(rows[0]["adjustment_factor"])
    product_abs_error=abs(first_factor-product)
    transitions=[]
    for i in range(1,len(rows)):
        a,b=dec(rows[i-1]["adjustment_factor"]),dec(rows[i]["adjustment_factor"])
        if a!=b: transitions.append({"date":rows[i]["date"],"relative_change_pct":float((b/a-1)*100) if a else None})
    def returns(field):
        vals=[]
        for i in range(1,len(rows)):
            p0,p1=dec(rows[i-1][field]),dec(rows[i][field])
            if p0 and p0>0 and p1 is not None: vals.append((rows[i]["date"],p1/p0-1))
        result={}
        for threshold in (Decimal("0.10"),Decimal("0.20"),Decimal("0.30")):
            hits=[(d,v) for d,v in vals if abs(v)>=threshold]
            near=sum(any(abs((parse_date(d)-parse_date(e["event_date"])).days)<=7 for e in events) for d,_ in hits)
            result[str(threshold)]={"count":len(hits),"within_7_calendar_days_of_event":near,"dates":[d for d,_ in hits]}
        return result
    gaps=[]
    for i in range(1,len(dates)):
        delta=(dates[i]-dates[i-1]).days
        if delta>10: gaps.append({"last_observed":dates[i-1].isoformat(),"next_observed":dates[i].isoformat(),"calendar_days":delta})
    pfeed=price_raw.get("priceAdjust",[]); sfeed=share_raw.get("instrumentShareChange",[])
    corporate_type_missing=sum(1 for e in pfeed if e.get("corporateTypeCode") is None)
    return {
        "candidate_rows":len(rows),"first_date":dates[0].isoformat(),"last_date":dates[-1].isoformat(),
        "price_adjust_events":len(price),"share_change_events":len(share),"overlap_share_events":len(overlaps),"standalone_share_events":len(standalone),
        "ambiguous_overlaps_multiple_price_candidates":[x for x in overlaps if x["multiple_price_candidates"]],"overlaps":overlaps,"standalone_share_events_detail":standalone,
        "price_feed_corporateTypeCode_missing":corporate_type_missing,"price_feed_rows":len(pfeed),"share_feed_rows":len(sfeed),
        "factor_transitions":len(transitions),"factor_transition_dates":transitions,
        "candidate_factor_product_abs_error_at_first_row":str(product_abs_error),"candidate_factor_product_matches_with_1e-30_tolerance":product_abs_error<=Decimal("1e-30"),
        "close_adjusted_equals_close_raw_times_factor_mismatches":arithmetic_mismatches,"max_arithmetic_abs_error":str(max_error),
        "raw_close_ohlc_violation_rows":len(raw_bad),"adjusted_close_ohlc_violation_rows":len(adj_bad),"raw_adjusted_ohlc_violation_date_sets_equal":raw_bad==adj_bad,
        "zero_volume_rows":zero_volume,"gaps_over_10_calendar_days":gaps,
        "daily_return_outliers": {"raw":returns("close_raw"),"candidate_adjusted":returns("close_adjusted")},
        "economic_correctness":"NOT_VERIFIED_OFFICIAL_EVENT_RECONCILIATION_REQUIRED",
        "event_completeness":"NOT_VERIFIED_ARCHIVE_HAS_ONLY_TWO_PROVIDER_FEEDS_NO_OFFICIAL_DISCLOSURE_SET",
    }

def chart_return_outliers(chart, events):
    rows=chart["rows"]; dates=sorted(rows); vals=[]
    for i in range(1,len(dates)):
        prev,cur=dates[i-1],dates[i]
        p0,p1=rows[prev].get("pc"),rows[cur].get("pc")
        if p0 and p0>0 and p1 is not None: vals.append((cur,p1/p0-1))
    result={}
    for threshold in (Decimal("0.10"),Decimal("0.20"),Decimal("0.30")):
        hits=[(d,v) for d,v in vals if abs(v)>=threshold]
        near=sum(any(abs((d-parse_date(e["event_date"])).days)<=7 for e in events) for d,_ in hits)
        result[str(threshold)]={"count":len(hits),"within_7_calendar_days_of_event":near,"dates":[d.isoformat() for d,_ in hits]}
    return result

def chart_comparison(a0,a1,candidate):
    r0,r1=a0["rows"],a1["rows"]
    d0,d1=set(r0),set(r1); common=sorted(d0&d1)
    identical=0; differing_by_field=Counter()
    for d in common:
        same=True
        for k in CHART_FIELDS[1:]:
            if r0[d][k]!=r1[d][k]: differing_by_field[k]+=1; same=False
        if same: identical+=1
    cdates={parse_date(r["date"]):r for r in candidate}
    candidate_match={}
    for field,cfield in CANDIDATE_MAP.items():
        matches=0; compared=0; adjusted_matches=0; adjusted_compared=0
        adjfield=cfield.replace("_raw","_adjusted")
        for d in sorted(d0 & cdates.keys()):
            v=r0[d][field]; rv=dec(cdates[d][cfield])
            if v is None: continue
            compared+=1
            if rv==v: matches+=1
            # Volume has no adjusted counterpart in this candidate schema.
            if adjfield in cdates[d]:
                av=dec(cdates[d][adjfield])
                adjusted_compared+=1
                if av==v: adjusted_matches+=1
        candidate_match[field]={"overlap_rows":compared,"exact_match_to_candidate_raw":matches,
                                "adjusted_overlap_rows":adjusted_compared,
                                "exact_match_to_candidate_adjusted":adjusted_matches if adjusted_compared else None}
    ratios={}
    for field in ("pmax","pmin","pf","pl","pc"):
        vals=[r0[d][field]/r1[d][field] for d in common if r0[d][field] is not None and r1[d][field] not in (None,0)]
        ratios[field]={"n":len(vals),"median_a0_over_a1":str(Decimal(str(statistics.median([float(v) for v in vals])))) if vals else None,"min":str(min(vals)) if vals else None,"max":str(max(vals)) if vals else None}
    return {"a0":a0["summary"],"a1":a1["summary"],"common_dates":len(common),"a0_only_dates":len(d0-d1),"a1_only_dates":len(d1-d0),"identical_full_rows":identical,"differing_rows":len(common)-identical,"differing_price_volume_fields":dict(differing_by_field),"a0_vs_candidate_exact_value_matches":candidate_match,"a0_over_a1_price_ratio_diagnostics":ratios,"semantic_conclusion":"PARAMETER_A0_MEANING_UNRESOLVED_NUMERIC_DIFFERENCE_ALONE_DOES_NOT_IDENTIFY_ADJUSTMENT_METHOD"}

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive",required=True)
    ap.add_argument("--a0")
    ap.add_argument("--a1")
    ap.add_argument("--calendar")
    ap.add_argument("--out-dir",required=True)
    args=ap.parse_args()
    archive=Path(args.archive); out=Path(args.out_dir)
    if out.exists(): raise SystemExit(f"Refusing to overwrite existing output directory: {out}")
    out.mkdir(parents=True)
    archive_hash,member_hashes,manifest,candidate,events,price_raw,share_raw=load_archive(archive)
    c_audit=candidate_audit(candidate,events,price_raw,share_raw)
    report={"work_id":WORK_ID,"mode":"offline_read_only","network_requests":0,"input_files_modified":False,"scoring_or_backtest_approval":False,
      "archive":{"path":str(archive),"size_bytes":archive.stat().st_size,"sha256":archive_hash,"member_sha256":member_hashes},
      "manifest_claims":{"foolad_raw_rows":manifest["results"][0]["raw_rows"],"corporate_action_completeness_verified":manifest["results"][0]["corporate_action_completeness_verified"],"method":manifest["results"][0]["method"]},
      "candidate_audit":c_audit,
      "checks":{
        "1_a0_parameter_semantics":{"status":"BLOCKED_A0_BYTES_AND_AUTHORITATIVE_PARAMETER_CONTRACT_REQUIRED"},
        "2_corporate_event_completeness":{"status":"NOT_VERIFIED_OFFICIAL_DISCLOSURES_REQUIRED"},
        "3_event_factor_correctness":{"status":"INTERNAL_ARITHMETIC_CHECKED_ECONOMIC_CORRECTNESS_NOT_VERIFIED"},
        "4_unusual_jumps_in_a0":{"status":"BLOCKED_A0_BYTES_REQUIRED_CANDIDATE_SERIES_DIAGNOSTIC_AVAILABLE"},
        "5_real_trading_session_gaps":{"status":"BLOCKED_OFFICIAL_TRADING_CALENDAR_REQUIRED"},
      },"chart_comparison":None,"calendar_comparison":None}
    if args.a0:
        a0=read_chart(Path(args.a0)); report["a0_existing_file_hash"] = sha(Path(args.a0).read_bytes())
        report["checks"]["1_a0_parameter_semantics"]={"status":"NUMERIC_COMPARISON_AVAILABLE_SOURCE_CONTRACT_STILL_REQUIRED"}
        report["checks"]["4_unusual_jumps_in_a0"]={"status":"A0_OUTLIER_SCAN_COMPLETED_REVIEW_EVENT_ALIGNMENT_REQUIRED","a0_rows":a0["summary"]["valid_rows"]}
        report["a0_daily_return_outliers"]=chart_return_outliers(a0,events)
        if args.a1:
            a1=read_chart(Path(args.a1))
            report["chart_comparison"]=chart_comparison(a0,a1,candidate)
            report["a1_daily_return_outliers"]=chart_return_outliers(a1,events)
        report["a0_gap_scan_over_10_calendar_days"]=[{"last_observed":sorted(a0["rows"])[i-1].isoformat(),"next_observed":sorted(a0["rows"])[i].isoformat(),"calendar_days":(sorted(a0["rows"])[i]-sorted(a0["rows"])[i-1]).days} for i in range(1,len(sorted(a0["rows"]))) if (sorted(a0["rows"])[i]-sorted(a0["rows"])[i-1]).days>10]
    if args.calendar:
        cal=read_calendar(Path(args.calendar)); obs=set(parse_date(r["date"]) for r in candidate)
        report["calendar_comparison"]={"calendar_dates":len(cal),"candidate_dates":len(obs),"candidate_dates_not_in_calendar":sorted(d.isoformat() for d in obs-cal),"calendar_sessions_missing_from_candidate":sorted(d.isoformat() for d in cal-obs)}
        report["checks"]["5_real_trading_session_gaps"]={"status":"CALENDAR_COMPARE_COMPLETED_REQUIRES_CLASSIFICATION_OF_EACH_MISS"}
    statuses=[x["status"] for x in report["checks"].values()]
    unresolved = [k for k,v in report["checks"].items() if "BLOCKED" in v["status"] or "NOT_VERIFIED" in v["status"]]
    if unresolved:
        report["final_status"] = "PARTIAL_OFFLINE_AUDIT_WITH_UNRESOLVED_EVIDENCE"
    else:
        report["final_status"] = "AUDIT_REVIEW_REQUIRED"
    report["execution_revision"] = "MS-FOOLAD-SIX-POINT-PARSER-FIX-20261120-01"
    report["parser_contract"] = "seven comma-separated fields per semicolon-delimited record; newline CSV also accepted"
    (out/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    lines=["# ممیزی یکپارچهٔ شش‌محوری فولاد","",f"- Work ID: `{WORK_ID}`",f"- وضعیت: `{report['final_status']}`","- اجرای آفلاین؛ درخواست شبکه: صفر؛ ورودی‌ها تغییر نکرده‌اند.","- تأیید منبع، تعدیل، scoring و backtest صادر نشده است.","","## نتایج candidate آرشیوی","",f"- ردیف‌ها: {c_audit['candidate_rows']:,}؛ بازه: {c_audit['first_date']} تا {c_audit['last_date']}",f"- رویدادها: {c_audit['price_adjust_events']} قیمت + {c_audit['share_change_events']} تغییر سهام؛ {c_audit['overlap_share_events']} هم‌پوشانی و {c_audit['standalone_share_events']} رویداد مستقل.",f"- تغییر ضریب: {c_audit['factor_transitions']}؛ خطای حسابی close×factor: {c_audit['close_adjusted_equals_close_raw_times_factor_mismatches']}؛ بیشینه خطا: {c_audit['max_arithmetic_abs_error']}",f"- نقض OHLC close: خام {c_audit['raw_close_ohlc_violation_rows']} و تعدیل‌شده {c_audit['adjusted_close_ohlc_violation_rows']}؛ مجموعه تاریخ‌ها برابر: {c_audit['raw_adjusted_ohlc_violation_date_sets_equal']}",f"- روزهای حجم صفر: {c_audit['zero_volume_rows']}؛ فاصله‌های بیش از ۱۰ روز در candidate: {len(c_audit['gaps_over_10_calendar_days'])}","","## هم‌پوشانی‌های پرریسک","", "| تاریخ تغییر سهام | تاریخ رویداد قیمت نزدیک | فاصله | نسبت سهام | نسبت قیمت | اختلاف نسبی |", "|---|---|---:|---:|---:|---:|"]
    for x in c_audit["overlaps"]:
        for p in x["near_price_events"]:
            lines.append(f"| {x['share_event_date']} | {p['price_event_date']} | {p['calendar_day_distance']} | {x['share_ratio']} | {p['price_ratio']} | {p['relative_ratio_difference_pct']:.2f}% |")
    check_labels = {
        "1_a0_parameter_semantics": "معنای پارامتر a=0",
        "2_corporate_event_completeness": "کامل‌بودن رویدادها",
        "3_event_factor_correctness": "صحت ضرایب",
        "4_unusual_jumps_in_a0": "جهش‌های غیرعادی a=0",
        "5_real_trading_session_gaps": "شکاف در تقویم جلسات",
    }
    lines += ["", "## وضعیت شش مورد", "", "| مورد | وضعیت ماشین |", "|---|---|"]
    for key, label in check_labels.items():
        lines.append(f"| {label} | `{report['checks'][key]['status']}` |")
    if report.get("chart_comparison"):
        comp = report["chart_comparison"]
        lines += ["", "## مقایسهٔ واقعی a=0 و a=1", "",
                  f"- a=0: {comp['a0']['valid_rows']:,} ردیف معتبر؛ {comp['a0']['invalid_rows']} رکورد نامعتبر؛ قالب `{comp['a0']['record_format']}`؛ بازه {comp['a0']['first_date']} تا {comp['a0']['last_date']}.",
                  f"- a=1: {comp['a1']['valid_rows']:,} ردیف معتبر؛ {comp['a1']['invalid_rows']} رکورد نامعتبر؛ قالب `{comp['a1']['record_format']}`؛ بازه {comp['a1']['first_date']} تا {comp['a1']['last_date']}.",
                  f"- تاریخ مشترک: {comp['common_dates']:,}؛ ردیف‌های کاملاً یکسان: {comp['identical_full_rows']:,}؛ ردیف‌های متفاوت: {comp['differing_rows']:,}.",
                  f"- اختلاف فیلدها: `{json.dumps(comp['differing_price_volume_fields'], ensure_ascii=False, sort_keys=True)}`.",
                  "- مقایسهٔ عددی به‌تنهایی معنای اقتصادی پارامترها یا صحت تعدیل را ثابت نمی‌کند."]
    if report.get("a0_daily_return_outliers"):
        lines += ["", "## جهش‌های سری a=0", ""]
        for th, stats in report["a0_daily_return_outliers"].items():
            lines.append(f"- |بازده روزانه| ≥ {float(th)*100:.0f}%: {stats['count']} مورد؛ {stats['within_7_calendar_days_of_event']} مورد در فاصلهٔ ۷ روزه از feed رویداد.")
    lines += ["", "## جهش‌های candidate", ""]
    for series in ("raw","candidate_adjusted"):
        lines.append(f"**{series}:**")
        for th,stats in c_audit["daily_return_outliers"][series].items(): lines.append(f"- |بازده روزانه| ≥ {float(th)*100:.0f}%: {stats['count']} مورد؛ {stats['within_7_calendar_days_of_event']} مورد در فاصلهٔ ۷ روزه از feed رویداد.")
    lines += ["", "## شکاف‌های candidate", ""]
    for g in c_audit["gaps_over_10_calendar_days"]: lines.append(f"- {g['last_observed']} تا {g['next_observed']}: {g['calendar_days']} روز تقویمی")
    lines += ["", "## اقدام لازم برای تکمیل", "", "1. در صورت نبود ورودی‌های معتبر در اجرای حاضر، همان بایت‌های موجود a0/a1 را بدون دریافت مجدد برای مقایسهٔ مستقیم استفاده کنید.", "2. ارائهٔ تقویم رسمی جلسات معاملاتی یا شواهد آرشیوی معادل؛ هیچ روزی با حدس به‌عنوان تعطیلی/توقف طبقه‌بندی نشود.", "3. تطبیق رویدادهای ۲۳ price-adjust و ۱۲ share-change با اطلاعیه‌های رسمی موجود؛ به‌ویژه هم‌پوشانی ۲۰۱۳ و رویداد ۲۰۲۲-۰۸-۰۹.", "4. تا تکمیل این موارد، وضعیت فولاد `REVIEW_REQUIRED` باقی می‌ماند.", ""]
    (out/"report.md").write_text("\n".join(lines),encoding="utf-8")
    print(json.dumps({"work_id":WORK_ID,"status":report["final_status"],"archive_sha256":archive_hash,"candidate_rows":c_audit["candidate_rows"],"event_counts":{"price":c_audit["price_adjust_events"],"share":c_audit["share_change_events"]},"factor_transitions":c_audit["factor_transitions"],"ohlc_violations":{"raw":c_audit["raw_close_ohlc_violation_rows"],"adjusted":c_audit["adjusted_close_ohlc_violation_rows"]},"candidate_gaps_gt10":len(c_audit["gaps_over_10_calendar_days"]),"reports":[str(out/"report.json"),str(out/"report.md")]},ensure_ascii=False,indent=2))

if __name__=="__main__": main()
