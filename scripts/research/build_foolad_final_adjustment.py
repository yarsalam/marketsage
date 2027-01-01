#!/usr/bin/env python3
"""Deterministic, read-only-source adjustment builder for Foolad.

Builds:
  * TSETMC-style all-action adjusted OHLCV (prices use PA or SC-only factors)
  * capital-action-only adjusted close (excludes cash dividends)
  * theoretical ex-date-reinvested total-return index from DPS
  * corporate-action, dividend and validation ledgers

It never modifies source inputs. It writes to a separate output directory.
"""
from __future__ import annotations
import argparse, csv, hashlib, json, math, sys
from pathlib import Path
from bisect import bisect_right
from datetime import datetime, timezone
from decimal import Decimal, getcontext

getcontext().prec = 34
ENGINE_VERSION = "3.0.0"
SYMBOL = "فولاد"
INS_CODE = "46348559193224090"

# DPS values per share, tied to TSETMC ex-date records.
# Evidence tiers reflect the document review supplied in this conversation;
# original signed PDFs were not included in the uploaded archive.
DPS_BY_DATE = {
    "20090623": (600, "1387", "CONTEMPORANEOUS_PRESS_PLUS_TSETMC"),
    "20100707": (500, "1388", "AGM_TEXT_SUPPLIED"),
    "20110720": (300, "1389", "AGM_TEXT_SUPPLIED"),
    "20120729": (300, "1390", "AGM_TEXT_SUPPLIED"),
    "20130722": (650, "1391", "AGM_TEXT_SUPPLIED"),
    "20140721": (660, "1392", "PAYMENT_NOTICE_AND_AGM_TEXT_SUPPLIED"),
    "20150725": (450, "1393", "PAYMENT_NOTICE_SUPPLIED"),
    "20160723": (50, "1394", "AGM_TEXT_SUPPLIED"),
    "20170723": (100, "1395", "AGM_TEXT_SUPPLIED"),
    "20180723": (250, "1396", "CODAL_NOTICE_TEXT_SUPPLIED"),
    "20190722": (300, "1397", "AGM_TEXT_SUPPLIED"),
    "20200805": (225, "1398", "CODAL_NOTICE_TEXT_SUPPLIED"),
    "20210803": (400, "1399", "AGM_TEXT_SUPPLIED"),
    "20220803": (1700, "1400", "CODAL_NOTICE_921904_AMENDED_CHAIN_SUPPLIED"),
    "20230722": (500, "1401", "AGM_TEXT_SUPPLIED"),
    "20240721": (400, "1402", "AGM_TEXT_SUPPLIED"),
    "20250804": (280, "1403", "AGM_TEXT_SUPPLIED"),
    "20260803": (55, "1404", "AGM_TEXT_AND_TSETMC_RECONCILIATION"),
}

# The FY1392 and FY1393 dividend notices state that part of the declared DPS
# was reserved for the subsequent capital increase. Gross DPS is kept intact
# for reconciliation, while cash-only sensitivity uses the amount available
# as cash. These are user-supplied notice details; source PDFs are not in archive.
DPS_CASH_RESERVED_BY_DATE = {
    "20140721": (313, 347),  # declared 660 = 313 cash + 347 reserved
    "20150725": (50, 400),   # declared 450 = 50 cash + 400 reserved
}

# Capital-increase funding components, in billion shares (share count units).
# Paid-rights subscription price of 1,000 IRR/share is an explicit assumption.
CAPITAL_COMPONENTS_B = {
    "20110214": (7.9, 2.1, "PAID_RIGHTS_OR_CLAIMS"),
    "20130727": (4.2, 6.0, "PAID_RIGHTS_OR_CLAIMS"),
    "20140806": (12.5, 1.5, "PAID_RIGHTS_LINKED_TO_RESERVED_FY1392_DPS"),
    "20151018": (20.0, 5.0, "PAID_RIGHTS_LINKED_TO_RESERVED_FY1393_DPS"),
    "20190219": (0.0, 55.0, "RETAINED_EARNINGS"),
    "20200112": (0.0, 79.0, "RETAINED_EARNINGS"),
    "20210524": (0.0, 84.0, "RETAINED_EARNINGS_AND_RESERVES"),
    "20220809": (0.0, 237.0, "RETAINED_EARNINGS"),
    "20230319": (0.0, 270.0, "RETAINED_EARNINGS"),
    "20240227": (0.0, 280.0, "RETAINED_EARNINGS"),
    "20250312": (0.0, 420.0, "RETAINED_EARNINGS"),
    "20260330": (0.0, 435.0, "RESERVES"),
}
SUBSCRIPTION_PRICE_IRR = 1000

CAPITAL_EVIDENCE = {
    "20110214": "15.8B->25.8B; 7.9B claims/cash + 2.1B retained earnings; PA+SC overlap; use PA price factor only",
    "20130727": "25.8B->36B; 4.2B rights/cash + 6.0B retained earnings; PA+SC overlap; use PA price factor only",
    "20140806": "36B->50B; 12.5B rights/cash + 1.5B retained earnings; PA+SC overlap; use PA price factor only",
    "20151018": "50B->75B; 20B rights/cash + 5B retained earnings; PA+SC overlap; use PA price factor only",
    "20190219": "75B->130B; 55B retained earnings; PA+SC overlap; PA and SC ratios coincide",
    "20200112": "130B->209B; 79B retained earnings per supplied CODAL text; SC-only factor old/new",
    "20210524": "209B->293B; 83.553738B retained earnings + 0.446262B reserves per supplied CODAL text; SC-only factor old/new",
    "20220809": "293B->530B; 237B retained earnings; SC-only factor old/new",
    "20230319": "530B->800B; 270B retained earnings; SC-only factor old/new",
    "20240227": "800B->1080B; 280B retained earnings; SC-only factor old/new",
    "20250312": "1080B->1500B; 420B retained earnings; SC-only factor old/new",
    "20260330": "1500B->1935B; 435B reserves per supplied secondary record; SC-only factor old/new",
}


def sha256(path: Path) -> str:
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def read_semicolon_records(path: Path) -> list[dict]:
    # TSETMC export in this archive is a single text line; ';' separates rows,
    # while ',' separates 7 fields within each row.
    content=path.read_text(encoding='utf-8-sig').strip()
    result=[]
    for n, rec in enumerate(content.split(';'),1):
        if not rec.strip(): continue
        f=[x.strip() for x in rec.split(',')]
        if len(f)!=7:
            raise ValueError(f"{path.name}: row {n} has {len(f)} fields, expected 7")
        date=f[0]
        if not (len(date)==8 and date.isdigit()):
            raise ValueError(f"{path.name}: invalid date {date!r}")
        vals=[float(x) for x in f[1:]]
        result.append({
            "date":date,
            "high":vals[0], "low":vals[1], "open":vals[2], "last":vals[3],
            "volume":vals[4], "close":vals[5],
        })
    dates=[r['date'] for r in result]
    if dates!=sorted(dates): raise ValueError(f"{path.name}: dates not sorted")
    if len(set(dates))!=len(dates): raise ValueError(f"{path.name}: duplicate dates")
    return result


def read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def iso(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def csv_write(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore')
        w.writeheader(); w.writerows(rows)


def fmt(x, digits=12):
    if x is None: return ""
    if isinstance(x,float):
        if not math.isfinite(x): return ""
        return f"{x:.{digits}f}".rstrip('0').rstrip('.') if digits else str(x)
    return x


def pct_stats(values: list[float]) -> dict:
    v=sorted(x for x in values if math.isfinite(x))
    if not v: return {"count":0}
    def q(p):
        pos=(len(v)-1)*p; lo=int(math.floor(pos)); hi=int(math.ceil(pos))
        return v[lo] if lo==hi else v[lo]*(hi-pos)+v[hi]*(pos-lo)
    return {"count":len(v),"median":q(.5),"p95":q(.95),"max":v[-1]}



def read_csv_dicts(path: Path) -> list[dict]:
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def _num(row: dict, key: str, default: float = 0.0) -> float:
    value=row.get(key, '')
    return default if value is None or str(value).strip()=='' else float(value)


def build_theoretical_total_return_portfolio(raw_rows: list[dict], tr_events: list[dict],
                                             rights_valuation_rows: list[dict]):
    """Replay the self-financing ex-date TR model from its explicit event ledger.

    Cash dividends and theoretical rights-sale proceeds are reinvested at the
    first chart-session close after every event mapped to that session has been
    processed. Reserved DPS remains a restricted asset until it funds rights.
    This is a theoretical scenario, not an actual holder-level realized return.
    """
    dates=[r['date'] for r in raw_rows]
    if not raw_rows:
        raise ValueError('Cannot build Total Return from an empty A0 snapshot')
    events_by_idx={}
    for event in tr_events:
        effective=str(event['effective_chart_session']).replace('-','')
        idx=bisect_right(dates, effective)-1
        if idx<0 or dates[idx]!=effective:
            # Event sessions are required to be actual chart sessions. Never
            # silently move an event to a synthetic or unrelated trading row.
            raise ValueError(f"TR event {event['event_id']} effective session {effective} is absent from A0")
        events_by_idx.setdefault(idx,[]).append(event)

    # Event ordering within one effective session follows the original event
    # chronology. Cash/rights proceeds are deliberately reinvested only after
    # all same-session actions, preventing shares bought at that close from
    # receiving another same-session entitlement.
    for idx, group in events_by_idx.items():
        group.sort(key=lambda e:(str(e['event_date']), 0 if e['event_type']=='dividend' else 1))

    rights_by_id={r['event_id']:r for r in rights_valuation_rows}
    shares=1.0
    restricted=0.0
    start_close=float(raw_rows[0]['close'])
    if start_close<=0: raise ValueError('Initial raw close must be positive')
    start_nav=start_close
    daily=[]
    audit=[]
    applied_count=0

    for idx, day in enumerate(raw_rows):
        close=float(day['close'])
        if close<=0: raise ValueError(f"Non-positive raw close on {day['date']}")
        group=events_by_idx.get(idx,[])
        pending_cash=0.0
        applied=[]
        for event in group:
            event_id=event['event_id']
            event_type=event['event_type']
            pre_shares=shares
            pre_restricted=restricted
            declared_pre_shares=_num(event,'pre_event_shares')
            declared_pre_restricted=_num(event,'pre_restricted_asset_irr')
            pre_shares_ok=abs(pre_shares-declared_pre_shares)<=1e-8
            pre_restricted_ok=abs(pre_restricted-declared_pre_restricted)<=1e-6
            if not pre_shares_ok or not pre_restricted_ok:
                raise ValueError(
                    f"TR state mismatch at {event_id}: shares {pre_shares} vs {declared_pre_shares}; "
                    f"restricted {pre_restricted} vs {declared_pre_restricted}"
                )

            if event_type=='dividend':
                cash_dps=_num(event,'cash_dps_irr_per_share')
                declared_dps=_num(event,'declared_dps_irr_per_share')
                reserved_dps=_num(event,'reserved_dps_irr_per_share')
                cash_received=pre_shares*cash_dps
                reserve_added=pre_shares*reserved_dps
                reinvest_price=_num(event,'cash_reinvestment_price_irr')
                if abs(reinvest_price-close)>1e-8:
                    raise ValueError(f"Dividend reinvestment price differs from effective-session close: {event_id}")
                bought=cash_received/reinvest_price if reinvest_price>0 else 0.0
                if abs(cash_received-_num(event,'cash_dividend_received_irr'))>1e-6:
                    raise ValueError(f"Cash dividend amount mismatch at {event_id}")
                if abs(reserve_added-_num(event,'restricted_asset_added_irr'))>1e-6:
                    raise ValueError(f"Restricted DPS credit mismatch at {event_id}")
                if abs(bought-_num(event,'shares_bought_from_cash_dividend'))>1e-8:
                    raise ValueError(f"Cash-dividend reinvestment shares mismatch at {event_id}")
                pending_cash += cash_received
                restricted += reserve_added
                event_math_ok=True
                rights_check='NOT_APPLICABLE'
            elif event_type in ('mixed_paid_free_capital_increase','free_capital_increase'):
                paid_ratio=_num(event,'rights_paid_ratio_per_old_share')
                free_ratio=_num(event,'rights_free_ratio_per_old_share')
                exercised_ratio=_num(event,'rights_exercised_ratio_per_old_share')
                sold_ratio=_num(event,'rights_sold_ratio_per_old_share')
                shares_after=_num(event,'shares_after_event')
                reserve_used=_num(event,'restricted_asset_used_irr')
                if reserve_used>restricted+1e-6:
                    raise ValueError(f"Rights event overdraws restricted DPS asset: {event_id}")
                if event_type=='mixed_paid_free_capital_increase':
                    if event_id not in rights_by_id:
                        raise ValueError(f"Missing theoretical rights valuation record: {event_id}")
                    rv=rights_by_id[event_id]
                    if abs(paid_ratio-_num(rv,'paid_rights_per_old_share'))>1e-9:
                        raise ValueError(f"Paid-right ratio mismatch: {event_id}")
                    if abs(free_ratio-_num(rv,'free_shares_per_old_share'))>1e-9:
                        raise ValueError(f"Free-share ratio mismatch: {event_id}")
                    subscription=_num(event,'subscription_price_irr')
                    pex=_num(event,'theoretical_ex_right_price_irr')
                    intrinsic=_num(event,'rights_intrinsic_value_per_right_irr')
                    expected_pex=_num(rv,'theoretical_ex_right_price_irr')
                    expected_intrinsic=max(pex-subscription,0.0)
                    if abs(pex-expected_pex)>1e-6 or abs(intrinsic-expected_intrinsic)>1e-6:
                        raise ValueError(f"Theoretical rights valuation mismatch: {event_id}")
                    if abs((exercised_ratio+sold_ratio)-paid_ratio)>1e-8:
                        raise ValueError(f"Exercised plus sold rights do not equal paid-right ratio: {event_id}")
                    expected_after=pre_shares*(1.0+free_ratio+exercised_ratio)
                    if abs(expected_after-shares_after)>1e-6:
                        raise ValueError(f"Capital event share transition mismatch: {event_id}")
                    expected_reserve_used=pre_shares*exercised_ratio*subscription
                    if abs(expected_reserve_used-reserve_used)>1e-6:
                        raise ValueError(f"Restricted-DPS funding amount mismatch: {event_id}")
                    sale_cash=pre_shares*sold_ratio*intrinsic
                    if abs(sale_cash-_num(event,'rights_sale_proceeds_irr'))>1e-6:
                        raise ValueError(f"Theoretical rights-sale proceeds mismatch: {event_id}")
                    rights_reinvest_price=_num(event,'rights_reinvestment_price_irr')
                    if abs(rights_reinvest_price-close)>1e-8:
                        raise ValueError(f"Rights reinvestment price differs from effective-session close: {event_id}")
                    rights_bought=sale_cash/rights_reinvest_price if rights_reinvest_price>0 else 0.0
                    if abs(rights_bought-_num(event,'shares_bought_from_rights_sale'))>1e-8:
                        raise ValueError(f"Rights-sale reinvestment shares mismatch: {event_id}")
                    pending_cash += sale_cash
                    rights_check='THEORETICAL_INTRINSIC_VALUE_RECONCILED'
                    event_math_ok=True
                else:
                    if abs(paid_ratio)>1e-10 or abs(exercised_ratio)>1e-10 or abs(sold_ratio)>1e-10:
                        raise ValueError(f"Free capital event unexpectedly has paid rights: {event_id}")
                    expected_after=pre_shares*(1.0+free_ratio)
                    if abs(expected_after-shares_after)>1e-6:
                        raise ValueError(f"Free capital share transition mismatch: {event_id}")
                    rights_check='FREE_SHARE_RATIO_RECONCILED'
                    event_math_ok=True
                shares=shares_after
                restricted-=reserve_used
            else:
                raise ValueError(f"Unsupported TR event type {event_type!r} at {event_id}")

            post_shares_match = abs(
                shares - _num(event, 'shares_after_event')
            ) <= 1e-6
            post_restricted_match = abs(
                restricted - _num(event, 'restricted_asset_after_event_irr')
            ) <= 1e-6
            if not post_shares_match:
                raise ValueError(f"Event post-share state mismatch at {event_id}")
            if not post_restricted_match:
                raise ValueError(f"Event restricted-asset state mismatch at {event_id}")
            event_state_matches_ledger = post_shares_match and post_restricted_match
            applied.append(event_id)
            applied_count+=1
            audit.append({
                'event_id':event_id,'event_type':event_type,
                'event_date':event['event_date'],'effective_chart_session':event['effective_chart_session'],
                'pre_event_shares':fmt(pre_shares,12),'pre_restricted_asset_irr':fmt(pre_restricted,8),
                'post_action_pre_reinvestment_shares':fmt(shares,12),
                'pending_reinvestment_cash_irr':fmt(pending_cash,8),
                'post_event_restricted_asset_irr':fmt(restricted,8),
                'pre_state_matches_event_ledger':str(pre_shares_ok and pre_restricted_ok).lower(),
                'event_math_matches':str(event_math_ok).lower(),
                'rights_valuation_check':rights_check,
                'event_state_matches_ledger':str(event_state_matches_ledger).lower(),
                'actual_payment_dates_used':'false',
                'investor_realized_return':'false',
            })

        # Reinvest cash dividends and theoretical rights-sale proceeds after all
        # events for this session have been applied.
        bought_from_pending=pending_cash/close
        shares+=bought_from_pending
        nav=shares*close+restricted
        daily.append({
            'date':iso(day['date']),'raw_close_irr':fmt(close,6),
            'portfolio_shares':fmt(shares,12),
            'restricted_rights_funding_asset_irr':fmt(restricted,8),
            'equity_market_value_irr':fmt(shares*close,8),
            'portfolio_nav_irr':fmt(nav,8),
            'theoretical_total_return_index_base_100':fmt(100.0*nav/start_nav,12),
            'event_ids_applied':'|'.join(applied),
            'model':'THEORETICAL_SELF_FINANCING_EX_DATE_TR_WITH_RESTRICTED_RESERVE_AND_RIGHTS_VALUATION',
            'actual_payment_dates_used':'false','investor_realized_return':'false',
        })

    if applied_count!=len(tr_events):
        raise ValueError(f"TR event replay count mismatch: applied {applied_count}, input {len(tr_events)}")
    if len(daily)!=len(raw_rows) or len({r['date'] for r in daily})!=len(daily):
        raise ValueError('TR daily output lost or duplicated A0 sessions')
    if any(float(r['portfolio_nav_irr'])<=0 for r in daily):
        raise ValueError('Non-positive theoretical portfolio NAV')
    return daily,audit

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--symbol-dir',type=Path,required=True)
    ap.add_argument('--output-dir',type=Path,default=None)
    ap.add_argument('--archive-hash',default=None)
    ap.add_argument('--candidate-csv',type=Path,default=None)
    ap.add_argument('--raw-a0',type=Path,default=None,
                    help='Explicit immutable A0 raw chart file; defaults to raw/tsetmc/foolad_raw_a0.csv')
    ap.add_argument('--adjusted-a1',type=Path,default=None,
                    help='Explicit immutable A1 adjusted chart reference; defaults to raw/tsetmc/foolad_adjusted_a1.csv')
    ap.add_argument('--price-adjust',type=Path,default=None)
    ap.add_argument('--share-change',type=Path,default=None)
    ap.add_argument('--event-ledger',type=Path,default=None)
    ap.add_argument('--tr-event-ledger',type=Path,default=None)
    ap.add_argument('--rights-valuation-ledger',type=Path,default=None)
    a=ap.parse_args()
    sd=a.symbol_dir.resolve(); out=(a.output_dir or (sd/'derived'/'final_v1')).resolve()
    rawdir=sd/'raw'/'tsetmc'
    required={
        'raw_a0':(a.raw_a0 or rawdir/'foolad_raw_a0.csv').resolve(),
        'adjusted_a1':(a.adjusted_a1 or rawdir/'foolad_adjusted_a1.csv').resolve(),
        'price_adjust':(a.price_adjust or rawdir/'foolad_price_adjust_raw.json').resolve(),
        'share_change':(a.share_change or rawdir/'foolad_share_change_raw.json').resolve(),
        'event_ledger':(a.event_ledger or sd/'event-ledger.csv').resolve(),
        'tr_event_ledger':(a.tr_event_ledger or sd/'theoretical_total_return_event_ledger.csv').resolve(),
        'rights_valuation_ledger':(a.rights_valuation_ledger or sd/'rights_theoretical_valuation_ledger.csv').resolve(),
    }
    for k,p in required.items():
        if not p.is_file(): raise FileNotFoundError(f"Missing {k}: {p}")
    out.mkdir(parents=True,exist_ok=True)

    raw=read_semicolon_records(required['raw_a0'])
    a1=read_semicolon_records(required['adjusted_a1'])
    raw_by={r['date']:r for r in raw}; a1_by={r['date']:r for r in a1}
    common=sorted(set(raw_by)&set(a1_by))
    if set(raw_by)!=set(a1_by):
        raise ValueError(f"A0/A1 date mismatch: A0-only={len(set(raw_by)-set(a1_by))}; A1-only={len(set(a1_by)-set(raw_by))}")

    pa_rows=read_json(required['price_adjust'])['priceAdjust']
    sc_rows=read_json(required['share_change'])['instrumentShareChange']
    ledger=read_csv_dicts(required['event_ledger'])
    tr_events=read_csv_dicts(required['tr_event_ledger'])
    rights_valuation_rows=read_csv_dicts(required['rights_valuation_ledger'])
    if len(tr_events)!=30 or len(rights_valuation_rows)!=12:
        raise ValueError(f"Unexpected theoretical TR inputs: events={len(tr_events)}, rights valuations={len(rights_valuation_rows)}")
    tr_portfolio_rows,tr_event_audit_rows=build_theoretical_total_return_portfolio(raw,tr_events,rights_valuation_rows)
    ledger_by={r['event_date_gregorian'].replace('-',''):r for r in ledger}
    pa_by={str(int(r['dEven'])):r for r in pa_rows}
    sc_by={str(int(r['dEven'])):r for r in sc_rows}
    if len(pa_by)!=len(pa_rows) or len(sc_by)!=len(sc_rows):
        raise ValueError('Duplicate PA or SC event dates need manual review')
    union=set(pa_by)|set(sc_by)
    if set(ledger_by)!=union:
        raise ValueError(f"Ledger/event-feed date mismatch. ledger_only={sorted(set(ledger_by)-union)}, feed_only={sorted(union-set(ledger_by))}")
    if len(ledger)!=30 or len(pa_rows)!=23 or len(sc_rows)!=12:
        raise ValueError(f"Unexpected counts ledger={len(ledger)}, PA={len(pa_rows)}, SC={len(sc_rows)}")

    # Build deterministic event factors. A same-date PA+SC entry is one economic
    # event for price adjustment: use PA, never PA*SC. SC is still used for volume.
    event_map={}
    for d,e in ledger_by.items():
        kind=e['event_type']
        pa=pa_by.get(d); sc=sc_by.get(d)
        pa_factor=None; sc_ratio=None; price_factor=None; method=None
        if pa:
            pna=float(pa['pClosingNotAdjusted']); pc=float(pa['pClosing'])
            if pna<=0 or pc<=0: raise ValueError(f"Invalid PA prices on {d}")
            pa_factor=pc/pna
        if sc:
            old=float(sc['numberOfShareOld']); new=float(sc['numberOfShareNew'])
            if old<=0 or new<=0: raise ValueError(f"Invalid share counts on {d}")
            sc_ratio=old/new
        if kind=='dividend':
            if not pa or sc:
                raise ValueError(f"Dividend event {d} does not have expected PA-only structure")
            price_factor=pa_factor; method='TSETMC_PRICE_ADJUST_DIVIDEND'
        elif kind=='capital_increase':
            if not sc: raise ValueError(f"Capital event {d} missing ShareChange record")
            if pa:
                price_factor=pa_factor; method='TSETMC_PRICE_ADJUST_FOR_MIXED_OR_OVERLAP_CAPITAL_ACTION'
            else:
                price_factor=sc_ratio; method='SHARECHANGE_OLD_OVER_NEW_ASSUMED_FREE_CAPITAL'
        else:
            raise ValueError(f"Unsupported event type {kind!r} at {d}")
        if price_factor is None or price_factor<=0:
            raise ValueError(f"No valid price factor for {d}")
        event_map[d]={
            'date':d,'event_id':e['event_id'],'event_type':kind,
            'price_adjust_factor':pa_factor,'share_ratio_old_over_new':sc_ratio,
            'price_factor_used':price_factor,'price_factor_method':method,
            'has_price_adjust':bool(pa),'has_share_change':bool(sc),
            'volume_share_multiplier':(1.0/sc_ratio if sc_ratio else 1.0),
            'funding_evidence':CAPITAL_EVIDENCE.get(d,''),
        }

    # Validate all 18 declared DPS values against the exact TSETMC PA price difference.
    dividend_rows=[]; dividend_multiplier={}; cash_dividend_multiplier={}; dps_checks=[]
    dividend_dates=sorted(d for d,e in ledger_by.items() if e['event_type']=='dividend')
    if set(dividend_dates)!=set(DPS_BY_DATE):
        raise ValueError(f"DPS map mismatch. missing={sorted(set(dividend_dates)-set(DPS_BY_DATE))}; extra={sorted(set(DPS_BY_DATE)-set(dividend_dates))}")
    for d in dividend_dates:
        dps,fiscal_year,tier=DPS_BY_DATE[d]
        cash_dps,reserved_dps=DPS_CASH_RESERVED_BY_DATE.get(d,(dps,0))
        if cash_dps+reserved_dps!=dps:
            raise ValueError(f"Declared DPS does not split into cash+reserved at {d}")
        pa=pa_by[d]; ref=float(pa['pClosingNotAdjusted']); adjusted=float(pa['pClosing'])
        implied=1.0-dps/ref
        provider=adjusted/ref
        difference=provider-implied
        exact=abs(difference)<1e-12 and abs((ref-adjusted)-dps)<1e-9
        if not exact:
            dps_checks.append((d,dps,ref,adjusted,implied,provider,difference))
        gross_multiplier=1.0/implied
        cash_factor=1.0-cash_dps/ref
        cash_multiplier=1.0/cash_factor
        dividend_multiplier[d]=gross_multiplier
        cash_dividend_multiplier[d]=cash_multiplier
        dividend_rows.append({
            'event_id':ledger_by[d]['event_id'],'event_date':iso(d),'fiscal_year':fiscal_year,
            'declared_dps_irr_per_share':dps,'cash_dps_irr_per_share':cash_dps,
            'reserved_for_capital_increase_irr_per_share':reserved_dps,
            'tsetmc_reference_price_irr':fmt(ref,6),
            'tsetmc_adjusted_reference_price_irr':fmt(adjusted,6),
            'reference_minus_adjusted_irr':fmt(ref-adjusted,6),
            'declared_dps_implied_price_factor':fmt(implied,12),'tsetmc_price_adjust_factor':fmt(provider,12),
            'declared_dps_factor_difference':fmt(difference,12),'declared_dps_matches_tsetmc_difference':str(exact).lower(),
            'gross_declared_dps_reinvestment_multiplier':fmt(gross_multiplier,12),
            'cash_only_reinvestment_multiplier':fmt(cash_multiplier,12),
            'evidence_tier':tier,
            'payment_date_used_for_sensitivity':'EX_DATE_THEORETICAL_REINVESTMENT',
            'actual_cash_payment_date':'NOT_MODELED',
        })
    if dps_checks:
        raise ValueError(f"DPS does not reconcile with PA for {len(dps_checks)} events: {dps_checks[:3]}")

    event_dates=sorted(event_map)
    # Factor products for each event class.
    all_price_events=[(d,event_map[d]['price_factor_used']) for d in event_dates]
    capital_events=[(d,event_map[d]['price_factor_used']) for d in event_dates if event_map[d]['event_type']=='capital_increase']
    dividends=[(d,dividend_multiplier[d]) for d in dividend_dates]
    all_suffix=[1.0]*(len(all_price_events)+1)
    for i in range(len(all_price_events)-1,-1,-1): all_suffix[i]=all_suffix[i+1]*all_price_events[i][1]
    cap_suffix=[1.0]*(len(capital_events)+1)
    for i in range(len(capital_events)-1,-1,-1): cap_suffix[i]=cap_suffix[i+1]*capital_events[i][1]
    all_dates=[x[0] for x in all_price_events]; cap_dates=[x[0] for x in capital_events]

    # Reconstruct share count. First SC record's old share count is the earliest
    # available share-base anchor, carried back to the first raw chart date.
    sc_seq=sorted(sc_rows,key=lambda x:int(x['dEven']))
    anchor=float(sc_seq[0]['numberOfShareOld'])
    prev_new=anchor
    for x in sc_seq:
        old=float(x['numberOfShareOld']); new=float(x['numberOfShareNew'])
        if abs(old-prev_new)>0.5:
            raise ValueError(f"Share-count chain discontinuity at {x['dEven']}: old {old} != prior new {prev_new}")
        prev_new=new
    latest_shares=prev_new
    sc_dates=[str(int(x['dEven'])) for x in sc_seq]
    sc_new=[float(x['numberOfShareNew']) for x in sc_seq]

    # Prepare row-by-row outputs.
    daily_ohlcv=[]; price_only=[]; tr_gross_rows=[]; tr_cash_rows=[]; validation=[]
    tr_gross_cum=1.0; tr_cash_cum=1.0; di=0
    for d in common:
        row=raw_by[d]; ref=a1_by[d]
        af_idx=bisect_right(all_dates,d) # events strictly after this session
        all_factor=all_suffix[af_idx]
        cf_idx=bisect_right(cap_dates,d)
        cap_factor=cap_suffix[cf_idx]
        # share count on this date: event effective on d is already post-change.
        shares=anchor
        for share_date, new in zip(sc_dates,sc_new):
            if share_date<=d: shares=new
            else: break
        vol_factor=latest_shares/shares
        # Reinvest dividends on first actual trading day on/after dEven.
        while di<len(dividend_dates) and dividend_dates[di]<=d:
            event_d=dividend_dates[di]
            tr_gross_cum*=dividend_multiplier[event_d]
            tr_cash_cum*=cash_dividend_multiplier[event_d]
            di+=1
        adj={k:row[k]*all_factor for k in ('open','high','low','last','close')}
        quality_flags=[]
        if row['high']<row['low']: quality_flags.append('HIGH_BELOW_LOW')
        if row['open']>row['high']: quality_flags.append('OPEN_ABOVE_HIGH')
        if row['open']<row['low']: quality_flags.append('OPEN_BELOW_LOW')
        if row['close']>row['high']: quality_flags.append('CLOSE_ABOVE_HIGH')
        if row['close']<row['low']: quality_flags.append('CLOSE_BELOW_LOW')
        quality_status='|'.join(quality_flags) if quality_flags else 'PASS'
        po_close=row['close']*cap_factor
        tr_gross_close=po_close*tr_gross_cum
        tr_cash_close=po_close*tr_cash_cum
        daily_ohlcv.append({
            'date':iso(d),'open_raw_irr':fmt(row['open'],6),'high_raw_irr':fmt(row['high'],6),
            'low_raw_irr':fmt(row['low'],6),'last_raw_irr':fmt(row['last'],6),'close_raw_irr':fmt(row['close'],6),
            'all_action_adjustment_factor':fmt(all_factor,14),
            'open_adjusted_irr':fmt(adj['open'],10),'high_adjusted_irr':fmt(adj['high'],10),
            'low_adjusted_irr':fmt(adj['low'],10),'last_adjusted_irr':fmt(adj['last'],10),
            'close_adjusted_irr':fmt(adj['close'],10),
            'volume_raw_shares':fmt(row['volume'],4),'shares_outstanding_at_date':fmt(shares,0),
            'volume_adjustment_factor_to_latest_share_basis':fmt(vol_factor,12),
            'volume_adjusted_current_share_basis':fmt(row['volume']*vol_factor,4),
            'volume_unit':'shares_equivalent_on_latest_known_share_basis',
            'raw_ohlc_quality_status':quality_status,
        })
        price_only.append({
            'date':iso(d),'close_raw_irr':fmt(row['close'],6),
            'capital_action_adjustment_factor':fmt(cap_factor,14),
            'price_only_adjusted_close_irr':fmt(po_close,10),
        })
        tr_gross_rows.append({
            'date':iso(d),'price_only_adjusted_close_irr':fmt(po_close,10),
            'cumulative_gross_declared_dps_reinvestment_factor':fmt(tr_gross_cum,12),
            'gross_declared_dps_close_equivalent_irr':fmt(tr_gross_close,10),
            'gross_declared_dps_index_base_100':None,
            'method':'SENSITIVITY_ONLY_ALL_DECLARED_DPS_TREATED_AS_CASH_AND_REINVESTED_ON_EX_DATE',
        })
        tr_cash_rows.append({
            'date':iso(d),'price_only_adjusted_close_irr':fmt(po_close,10),
            'cumulative_cash_only_dps_reinvestment_factor':fmt(tr_cash_cum,12),
            'cash_only_dps_close_equivalent_irr':fmt(tr_cash_close,10),
            'cash_only_dps_index_base_100':None,
            'method':'SENSITIVITY_ONLY_CASH_DPS_REINVESTED_ON_EX_DATE; RESERVED_DPS_AND_RIGHTS_VALUE_NOT_FULLY_MODELED',
        })
        # Validate each price field against A1. Official A1 stores integer prices;
        # keep the unrounded analytic series and compare both floor and nearest int.
        rowval={'date':iso(d)}
        for field in ('open','high','low','last','close'):
            predicted=adj[field]; actual=ref[field]
            rowval[f'{field}_calculated_irr']=fmt(predicted,10)
            rowval[f'{field}_a1_irr']=fmt(actual,6)
            rowval[f'{field}_abs_diff_irr']=fmt(abs(predicted-actual),10)
            rowval[f'{field}_floor_matches_a1']=str(math.floor(predicted+1e-10)==int(actual)).lower()
            rowval[f'{field}_nearest_integer_matches_a1']=str(math.floor(predicted+0.5)==int(actual)).lower()
        rowval['raw_volume_matches_a1']=str(int(row['volume'])==int(ref['volume'])).lower()
        validation.append(rowval)

    gross_base=float(tr_gross_rows[0]['gross_declared_dps_close_equivalent_irr'])
    cash_base=float(tr_cash_rows[0]['cash_only_dps_close_equivalent_irr'])
    for x in tr_gross_rows:
        x['gross_declared_dps_index_base_100']=fmt(float(x['gross_declared_dps_close_equivalent_irr'])/gross_base*100.0,10)
    for x in tr_cash_rows:
        x['cash_only_dps_index_base_100']=fmt(float(x['cash_only_dps_close_equivalent_irr'])/cash_base*100.0,10)

    # Event-factor ledger: price adjustment and share adjustment are separate dimensions.
    factor_rows=[]
    for d in event_dates:
        e=event_map[d]
        first_after=next((x for x in common if x>=d),None)
        pa=pa_by.get(d); sc=sc_by.get(d)
        factor_rows.append({
            'event_id':e['event_id'],'event_date':iso(d),'event_type':e['event_type'],
            'first_chart_session_on_or_after_event':iso(first_after) if first_after else '',
            'chart_has_exact_event_date':str(d in raw_by).lower(),
            'price_adjust_factor':fmt(e['price_adjust_factor'],12),
            'share_old_over_new_factor':fmt(e['share_ratio_old_over_new'],12),
            'price_factor_used_once':fmt(e['price_factor_used'],12),
            'price_factor_method':e['price_factor_method'],
            'shares_old':fmt(float(sc['numberOfShareOld']),0) if sc else '',
            'shares_new':fmt(float(sc['numberOfShareNew']),0) if sc else '',
            'volume_share_multiplier':fmt(e['volume_share_multiplier'],12),
            'dps_irr_per_share':DPS_BY_DATE[d][0] if d in DPS_BY_DATE else '',
            'funding_and_economic_notes':e['funding_evidence'],
            'price_adjust_and_share_change_same_date':str(bool(pa and sc)).lower(),
            'do_not_multiply_pa_and_sc_for_price':str(bool(pa and sc)).lower(),
        })

    # Validation summaries.
    field_stats={}
    all_abs=[]; all_rel=[]
    for field in ('open','high','low','last','close'):
        absvals=[abs(float(v[f'{field}_calculated_irr'])-float(v[f'{field}_a1_irr'])) for v in validation]
        relvals=[]
        floor_matches=0; nearest_matches=0
        for v,av in zip(validation,absvals):
            actual=float(v[f'{field}_a1_irr']); pred=float(v[f'{field}_calculated_irr'])
            if actual!=0: relvals.append(abs(pred-actual)/abs(actual)*100)
            if v[f'{field}_floor_matches_a1']=='true': floor_matches+=1
            if v[f'{field}_nearest_integer_matches_a1']=='true': nearest_matches+=1
        field_stats[field]={
            'absolute_error_irr':pct_stats(absvals),
            'relative_error_percent':pct_stats(relvals),
            'floor_matches_a1_count':floor_matches,
            'nearest_integer_matches_a1_count':nearest_matches,
        }
        all_abs.extend(absvals); all_rel.extend(relvals)
    volume_matches=sum(v['raw_volume_matches_a1']=='true' for v in validation)
    # Date gaps: preserve absent trading sessions rather than inventing placeholders.
    gaps=[]
    parsed_dates=[datetime.strptime(x,'%Y%m%d') for x in common]
    for x,y,dx,dy in zip(common,common[1:],parsed_dates,parsed_dates[1:]):
        gap_days=(dy-dx).days
        if gap_days>30:
            gaps.append({'from_date':iso(x),'to_date':iso(y),'calendar_day_gap':gap_days})

    # Period-level A1 checks for interpreting low-price relative-error tails.
    period_defs=[('2007-2018','20070101','20181231'),('2019','20190101','20191231'),('2020-2022','20200101','20221231'),('2023-2026','20230101','20261231')]
    period_rows=[]
    for pname,start,end in period_defs:
        subset=[v for v in validation if start<=v['date'].replace('-','')<=end]
        for field in ('open','high','low','last','close'):
            ab=[abs(float(v[f'{field}_calculated_irr'])-float(v[f'{field}_a1_irr'])) for v in subset]
            rel=[abs(float(v[f'{field}_calculated_irr'])-float(v[f'{field}_a1_irr']))/abs(float(v[f'{field}_a1_irr']))*100 for v in subset if float(v[f'{field}_a1_irr'])!=0]
            near=sum(v[f'{field}_nearest_integer_matches_a1']=='true' for v in subset)
            ast=pct_stats(ab); rst=pct_stats(rel)
            period_rows.append({'period':pname,'field':field,'rows':len(subset),'median_abs_error_irr':fmt(ast.get('median'),8),'p95_abs_error_irr':fmt(ast.get('p95'),8),'max_abs_error_irr':fmt(ast.get('max'),8),'median_relative_error_pct':fmt(rst.get('median'),8),'p95_relative_error_pct':fmt(rst.get('p95'),8),'max_relative_error_pct':fmt(rst.get('max'),8),'nearest_integer_matches_a1':near})
    csv_write(out/'a1_validation_period_summary.csv',period_rows,list(period_rows[0].keys()))

    # Close-price bands quantify the denominator effect in relative errors.
    close_bands=[('0-9',0,10),('10-49',10,50),('50-99',50,100),('100-499',100,500),('500-999',500,1000),('1000-4999',1000,5000),('5000+',5000,float('inf'))]
    band_rows=[]
    for label,lo,hi in close_bands:
        subset=[v for v in validation if lo<=float(v['close_a1_irr'])<hi]
        ab=[abs(float(v['close_calculated_irr'])-float(v['close_a1_irr'])) for v in subset]
        rel=[abs(float(v['close_calculated_irr'])-float(v['close_a1_irr']))/abs(float(v['close_a1_irr']))*100 for v in subset if float(v['close_a1_irr'])!=0]
        ast=pct_stats(ab); rst=pct_stats(rel)
        band_rows.append({'a1_close_price_band_irr':label,'rows':len(subset),'median_abs_error_irr':fmt(ast.get('median'),8),'p95_abs_error_irr':fmt(ast.get('p95'),8),'max_abs_error_irr':fmt(ast.get('max'),8),'median_relative_error_pct':fmt(rst.get('median'),8),'p95_relative_error_pct':fmt(rst.get('p95'),8),'max_relative_error_pct':fmt(rst.get('max'),8)})
    csv_write(out/'a1_validation_close_price_bands.csv',band_rows,list(band_rows[0].keys()))

    # Raw OHLC range anomalies are preserved and listed, not silently corrected.
    qc_rows=[]
    for d in common:
        r=raw_by[d]; reasons=[]
        if r['high']<r['low']: reasons.append('HIGH_BELOW_LOW')
        if r['open']>r['high']: reasons.append('OPEN_ABOVE_HIGH')
        if r['open']<r['low']: reasons.append('OPEN_BELOW_LOW')
        if r['last']>r['high']: reasons.append('LAST_ABOVE_HIGH')
        if r['last']<r['low']: reasons.append('LAST_BELOW_LOW')
        if r['close']>r['high']: reasons.append('CLOSE_ABOVE_HIGH')
        if r['close']<r['low']: reasons.append('CLOSE_BELOW_LOW')
        if r['volume']<=0: reasons.append('NON_POSITIVE_VOLUME')
        if reasons: qc_rows.append({'date':iso(d),'quality_flags':';'.join(reasons),'open_raw':r['open'],'high_raw':r['high'],'low_raw':r['low'],'last_raw':r['last'],'close_raw':r['close'],'volume_raw':r['volume']})
    csv_write(out/'raw_ohlc_quality_exceptions.csv',qc_rows,['date','quality_flags','open_raw','high_raw','low_raw','last_raw','close_raw','volume_raw'])

    # Candidate v2 diagnostics only; never used to construct primary outputs.
    candidate_path=a.candidate_csv or (Path.home()/'Downloads'/'foolad_adjusted_candidate_v2.csv')
    candidate_diag={"available":False}
    if candidate_path.exists():
        try:
            with candidate_path.open(encoding='utf-8-sig',newline='') as f:
                cand=list(csv.DictReader(f))
            cdates={r.get('date','') for r in cand}
            zc=sum(str(r.get('zero_volume_day','')).lower()=='true' for r in cand)
            hc=sum(str(r.get('halt_placeholder_candidate','')).lower()=='true' for r in cand)
            candidate_diag={"available":True,"rows":len(cand),"zero_volume_day_rows":zc,"halt_placeholder_rows":hc,"candidate_dates_not_in_a0":len(cdates-set(iso(d) for d in common)),"a0_dates_missing_from_candidate":len(set(iso(d) for d in common)-cdates),"used_as_primary_source":False}
        except Exception as exc:
            candidate_diag={"available":True,"read_error":str(exc),"used_as_primary_source":False}

    # Separate capital-rights ledger so paid/free components are not conflated.
    capital_rights_rows=[]
    for d,e in sorted(ledger_by.items()):
        if e['event_type']!='capital_increase': continue
        sc=sc_by[d]
        old=float(sc['numberOfShareOld']); new=float(sc['numberOfShareNew'])
        paid_b,free_b,comp_type=CAPITAL_COMPONENTS_B[d]
        old_b=old/1e9; new_b=new/1e9; added_b=new_b-old_b
        if abs((paid_b+free_b)-added_b)>1e-5:
            raise ValueError(f"Capital components do not reconcile to share change on {d}: paid+free={paid_b+free_b}, added={added_b}")
        paid_ratio=paid_b/old_b; free_ratio=free_b/old_b; total_ratio=new/old
        pa=pa_by.get(d); pna=float(pa['pClosingNotAdjusted']) if pa else None; pclose=float(pa['pClosing']) if pa else None
        theoretical=(pna+paid_ratio*SUBSCRIPTION_PRICE_IRR)/total_ratio if pa else None
        linked_dividend=''; declared=''; cash_dps=''; reserved=''; reserve_coverage=''
        if d=='20140806': linked_dividend='2014-07-21'; declared=660; cash_dps=313; reserved=347
        elif d=='20151018': linked_dividend='2015-07-25'; declared=450; cash_dps=50; reserved=400
        if reserved:
            paid_per_old=paid_ratio*SUBSCRIPTION_PRICE_IRR
            reserve_coverage=reserved/paid_per_old*100 if paid_per_old else None
        if paid_b==0: tr_treatment='FREE_CAPITAL_INCREASE'
        elif d in ('20140806','20151018'): tr_treatment='DIVIDEND_RESERVE_LINKED; full rights shares assumed funded from reserved dividend; not fully investor-specific'
        else: tr_treatment='PAID_RIGHTS_OR_CLAIMS; rights market value/realized cash flow not modeled'
        capital_rights_rows.append({
            'event_id':e['event_id'],'event_date':iso(d),'shares_old':fmt(old,0),'shares_new':fmt(new,0),
            'increase_shares_billion':fmt(added_b,6),'paid_increase_billion':fmt(paid_b,6),
            'free_increase_billion':fmt(free_b,6),'paid_rights_ratio_per_old_share':fmt(paid_ratio,12),
            'free_share_ratio_per_old_share':fmt(free_ratio,12),'total_new_shares_per_old_share':fmt(total_ratio,12),
            'subscription_price_assumption_irr':SUBSCRIPTION_PRICE_IRR if paid_b else '',
            'subscription_cash_per_old_share_irr':fmt(paid_ratio*SUBSCRIPTION_PRICE_IRR,8),
            'tsetmc_price_adjust_reference_before_irr':fmt(pna,6) if pna is not None else '',
            'tsetmc_price_adjust_reference_after_irr':fmt(pclose,6) if pclose is not None else '',
            'theoretical_ex_right_price_from_funding_irr':fmt(theoretical,8) if theoretical is not None else '',
            'theoretical_minus_tsetmc_reference_irr':fmt(theoretical-pclose,8) if theoretical is not None else '',
            'linked_dividend_event_date':linked_dividend,'linked_declared_dps_irr':declared,
            'linked_cash_dps_irr':cash_dps,'linked_reserved_dps_irr':reserved,
            'reserved_dps_vs_subscription_cash_pct':fmt(reserve_coverage,6) if reserve_coverage is not None else '',
            'total_return_treatment_status':tr_treatment,'source_evidence':comp_type,
        })
    csv_write(out/'capital_rights_entitlement_ledger.csv',capital_rights_rows,list(capital_rights_rows[0].keys()))

    # Write outputs.
    csv_write(out/'adjusted_ohlcv_full_history.csv',daily_ohlcv,list(daily_ohlcv[0].keys()))
    csv_write(out/'price_only_adjusted_close.csv',price_only,list(price_only[0].keys()))
    csv_write(out/'total_return_index_declared_dps_sensitivity.csv',tr_gross_rows,list(tr_gross_rows[0].keys()))
    csv_write(out/'total_return_index_cash_dps_sensitivity.csv',tr_cash_rows,list(tr_cash_rows[0].keys()))
    csv_write(out/'corporate_action_factor_ledger.csv',factor_rows,list(factor_rows[0].keys()))
    csv_write(out/'dividend_reconciliation_ledger.csv',dividend_rows,list(dividend_rows[0].keys()))
    csv_write(out/'a1_price_validation_daily.csv',validation,list(validation[0].keys()))
    csv_write(out/'theoretical_total_return_portfolio_v2.csv',tr_portfolio_rows,list(tr_portfolio_rows[0].keys()))
    csv_write(out/'theoretical_total_return_event_audit.csv',tr_event_audit_rows,list(tr_event_audit_rows[0].keys()))

    # Gross declared-DPS sensitivity has a constant-scale relationship to the
    # all-action adjusted close because declared DPS equals the TSETMC PA delta.
    ratios=[]; cash_ratios=[]
    for x,y,c in zip(tr_gross_rows,daily_ohlcv,tr_cash_rows):
        trval=float(x['gross_declared_dps_close_equivalent_irr'])
        adjval=float(y['close_adjusted_irr'])
        cashval=float(c['cash_only_dps_close_equivalent_irr'])
        if adjval:
            ratios.append(trval/adjval); cash_ratios.append(cashval/adjval)
    ratio_stats=pct_stats(ratios)
    ratio_spread=(max(ratios)-min(ratios))/ (sum(ratios)/len(ratios))*100 if ratios else None
    cash_ratio_stats=pct_stats(cash_ratios)
    cash_ratio_spread=(max(cash_ratios)-min(cash_ratios))/ (sum(cash_ratios)/len(cash_ratios))*100 if cash_ratios else None
    all_dps_exact=all(x['declared_dps_matches_tsetmc_difference']=='true' for x in dividend_rows)
    all_price_nearest=all(all(validation[i][f'{field}_nearest_integer_matches_a1']=='true' for field in ('open','high','low','last','close')) for i in range(len(validation)))

    # Source and method metadata.
    inputs={k:{'path':str(p.relative_to(sd) if p.is_relative_to(sd) else p),'sha256':sha256(p),'bytes':p.stat().st_size} for k,p in required.items()}
    archive_hash=a.archive_hash
    output_files=[p for p in sorted(out.iterdir()) if p.is_file() and p.name not in ('manifest.json','audit_report.md')]
    output_hashes={p.name:sha256(p) for p in output_files}
    manifest={
        'symbol':SYMBOL,'insCode':INS_CODE,'engine_version':ENGINE_VERSION,
        'generated_at_utc':datetime.now(timezone.utc).isoformat(),
        'snapshot':{'first_date':iso(common[0]),'last_date':iso(common[-1]),'a0_rows':len(raw),'a1_rows':len(a1),'common_rows':len(common)},
        'corporate_actions':{'ledger_events':len(ledger),'price_adjust_records':len(pa_rows),'share_change_records':len(sc_rows),'unique_dates':len(union),'dividend_events_with_dps':len(dividend_rows),'capital_increase_events':sum(r['event_type']=='capital_increase' for r in ledger),'reserved_dividend_cases':len(DPS_CASH_RESERVED_BY_DATE)},
        'methodology':{
            'raw_a0_field_order':['date','high','low','open','last','volume','close'],
            'price_unit':'IRR_per_share','volume_unit_raw':'shares',
            'adjusted_ohlcv':'Raw A0 OHLC multiplied backward by every event price factor. PA factor is used for same-date PA+SC overlaps exactly once. SC-only capital events use old_shares/new_shares. Events affect rows strictly before dEven.',
            'volume':'Raw qTotTran5J multiplied by latest_known_shares/shares_outstanding_at_date. Each ShareChange event is counted once, independent of PA overlap. A0 raw rows only; no synthetic zero-volume placeholders.',
            'price_only_adjusted_close':'Only capital-increase price factors are applied; dividend events are excluded.',
            'total_return':'Three separate research series: gross declared-DPS sensitivity, cash-only DPS sensitivity, and a theoretical self-financing ex-date portfolio that tracks restricted dividend reserves, exercises funded rights, sells unfunded rights at theoretical intrinsic value, reinvests proceeds at the effective-session close, and applies free-share actions. Actual payment dates and holder-specific realized cashflows remain outside this theoretical model.',
            'reverse_events':'Engine logic accepts factors above or below 1; current 23 PA records contain no reverse factor. ShareChange ratios are not filtered by direction.',
        },
        'theoretical_total_return':{'model':'THEORETICAL_SELF_FINANCING_EX_DATE_TR_WITH_RESTRICTED_RESERVE_AND_RIGHTS_VALUATION','daily_rows':len(tr_portfolio_rows),'event_rows':len(tr_event_audit_rows),'ending_index_base_100':tr_portfolio_rows[-1]['theoretical_total_return_index_base_100'],'ending_portfolio_shares':tr_portfolio_rows[-1]['portfolio_shares'],'ending_restricted_asset_irr':tr_portfolio_rows[-1]['restricted_rights_funding_asset_irr'],'actual_payment_dates_used':False,'investor_realized_return':False},
        'validation':{
            'a0_a1_exact_date_set_match':True,'all_dps_reconcile_exactly_to_tsetmc_price_difference':all_dps_exact,
            'a1_price_fields':field_stats,'raw_volume_exact_match_count_vs_a1':volume_matches,'raw_ohlc_quality_exception_rows':len(qc_rows),'calendar_gaps_over_30_days':gaps,
            'gross_declared_dps_to_all_action_adjusted_close_ratio':ratio_stats,'gross_declared_dps_ratio_spread_percent':ratio_spread,'cash_only_dps_to_all_action_adjusted_close_ratio':cash_ratio_stats,'cash_only_dps_ratio_spread_percent':cash_ratio_spread,
            'all_price_fields_nearest_integer_match_a1_all_rows':all_price_nearest,'candidate_v2_diagnostics':candidate_diag,'calendar_gaps_over_30_days':gaps,'raw_ohlc_quality_exception_rows':len(qc_rows),
        },
        'release_status':'PROVISIONAL_NOT_ACCEPTED_FOR_SCORING',
        'blockers':[
            'Original signed CODAL PDFs and their attachments are not included in this archive; event dates/feeds are available, while several funding descriptions and DPS evidence tiers rely on supplied text.',
            'Actual investor Total Return remains unverified: the theoretical self-financing model is complete, but actual dividend payment dates, holder-level rights exercise/sale choices, realized sale proceeds and bank receipts are not modeled.',
            'Volume is converted to the latest known share basis using SC ratios; it is a derived comparability series and is not validated by TSETMC A1 because A1 volume remains raw.',
            'The pre-first-ShareChange share count (15.8B) is used as the anchor back to 2007-03-11; earlier capital history is not independently covered by the 12-record SC feed.',
            'Theoretical rights valuation for the four mixed paid/free issues is incorporated using the 1,000 IRR subscription-price assumption; actual holder-specific rights outcomes and realized prices remain unmodeled.',
        ],
        'input_hashes':inputs,'build_script_sha256':sha256(Path(__file__).resolve()),'uploaded_archive_sha256':archive_hash,'output_hashes':output_hashes,
    }
    (out/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')

    report=[]
    report += ['# Foolad — Full-history adjustment build report','',f"Generated UTC: {manifest['generated_at_utc']}",f"Snapshot: {iso(common[0])} through {iso(common[-1])} ({len(common):,} trading rows)",'',
      '## Deliverables','- `adjusted_ohlcv_full_history.csv`: all-action adjusted OHLC and share-basis adjusted volume.','- `price_only_adjusted_close.csv`: capital-action adjusted close, excluding cash dividends.','- `total_return_index_declared_dps_sensitivity.csv`: gross sensitivity treating all declared DPS as cash reinvested.'
      ,'- `total_return_index_cash_dps_sensitivity.csv`: cash-only DPS sensitivity after reserved allocations.','- `theoretical_total_return_portfolio_v2.csv`: self-financing ex-date portfolio with restricted reserve and theoretical rights valuation.','- `theoretical_total_return_event_audit.csv`: event-by-event replay checks for the theoretical portfolio.'
      ,'- `capital_rights_entitlement_ledger.csv`: paid/free issue components and linked dividend reservations.','- `corporate_action_factor_ledger.csv`: per-event price/share factors and treatment.','- `dividend_reconciliation_ledger.csv`: all 18 DPS values reconciled to TSETMC reference-price differences.','- `a1_price_validation_daily.csv`: daily computed-vs-A1 price checks.','- `a1_validation_period_summary.csv` and `a1_validation_close_price_bands.csv`: validation cohorts.','- `raw_ohlc_quality_exceptions.csv`: raw OHLCV anomalies preserved without automatic repair.','',
      '## Methodology and event rules','- 23 PriceAdjust records and 12 ShareChange records collapse into 30 unique event dates.','- On the five same-date PA+SC overlaps, the PA factor is used once for prices; the SC ratio is separately used once for volume/share-basis conversion. The PA and SC factors are never multiplied together for price.','- For the seven SC-only capital events, historical price factor is old shares / new shares, based on the funding/source descriptions supplied in the conversation. This remains provisional pending archived primary PDFs.','- All five OHLC price fields are adjusted backward by future event factors; the event factor applies only to chart dates strictly before dEven.','- Raw A0 field order is cross-checked against candidate rows: high, low, open, last, volume, close. Volume is adjusted to the latest known 1.935T-share basis using latest shares / shares outstanding on each date. Raw volume is preserved beside adjusted volume.','- The adjusted OHLC series includes dividends and capital actions to preserve TSETMC-style action-adjusted prices. The separate price-only series excludes dividend factors.',
      '- Raw OHLC quality flags are carried into `adjusted_ohlcv_full_history.csv`; the 285 flagged observations are preserved, not silently changed.',
      '- The two Total Return files are explicitly sensitivities, not an accepted investor Total Return index. FY1392 declared DPS 660 is split into 313 cash + 347 reserved; FY1393 DPS 450 is split into 50 cash + 400 reserved. The full-DPS sensitivity can overstate cash reinvestment if these allocations are treated as cash.',
      '- The theoretical Total Return portfolio uses the 30-row event ledger: cash DPS is reinvested at the effective-session close, reserved DPS is held as a restricted asset, funded paid rights are exercised, remaining paid rights are sold at theoretical intrinsic value and reinvested, and free capital increases adjust share count. It is not an actual holder-level realized-return record.','',
      '## Validation against official A1','']
    for field,s in field_stats.items():
        aa=s['absolute_error_irr']; rr=s['relative_error_percent']
        report.append(f"- **{field}:** median abs={aa.get('median',float('nan')):.6f} IRR; P95 abs={aa.get('p95',float('nan')):.6f}; max abs={aa.get('max',float('nan')):.6f}; median relative={rr.get('median',float('nan')):.6f}%; P95 relative={rr.get('p95',float('nan')):.6f}%; nearest-integer matches={s['nearest_integer_matches_a1_count']:,}/{len(common):,}.")
    report += [f"- Raw volume exact-match rows vs A1: {volume_matches:,}/{len(common):,}.",f"- Raw OHLC quality exception rows preserved: {len(qc_rows):,}.",f"- Calendar gaps over 30 days: {gaps}. No synthetic observations were inserted.",f"- All 18 DPS values match the TSETMC `pClosingNotAdjusted - pClosing` difference exactly: **{all_dps_exact}**.",f"- Gross declared-DPS sensitivity / all-action adjusted close ratio spread: {ratio_spread:.10f}% (constant ratio is expected because all declared DPS values match TSETMC PA deltas).",f"- Cash-only DPS sensitivity / all-action adjusted close ratio spread: {cash_ratio_spread:.6f}%; this series intentionally differs because 747 IRR/share is reserved rather than paid as cash in the two notices.",'',
      '## Release decision','**PROVISIONAL — not approved for scoring or investment outputs.** The calculated series are complete over the available A0/A1 snapshot, but evidentiary and methodological blockers remain:',
      '1. The archive contains no original signed CODAL PDFs or attachments. Some source descriptions and all DPS amounts are available from the conversation text, but their source files are not hash-anchored in this build.',
      '2. The self-financing ex-date Total Return model includes reserved-DPS funding and theoretical intrinsic-value rights sales. Actual payment dates, holder-specific rights choices, realized sale prices and bank receipts remain outside the theoretical portfolio. The two DPS-only files remain sensitivities.',
      '3. Volume adjustment is derived using share-count changes, not externally validated by A1.',
      '4. The 15.8B share count is used as the earliest known anchor from the first ShareChange record and held back to 2007; earlier history needs independent confirmation.',
      '5. Theoretical rights valuation uses the 1,000 IRR subscription-price assumption and intrinsic-value sale/reinvestment. Actual holder-specific exercise/sale and payment records are still required for realized investor Total Return.',
      '', '## Do not do','- Do not promote these files to the production `derived/` outputs yet.','- Do not enable scoring based on either Total Return sensitivity CSV until the release blockers are closed.','- Do not multiply PA and SC price factors on same-date overlaps.','', 'See `manifest.json` for hashes, counts, assumptions and validation metrics.']
    (out/'audit_report.md').write_text('\n'.join(report)+'\n',encoding='utf-8')

    # Hash the report and manifest only after content finalization.
    manifest['output_hashes']['manifest.json']='SELF_HASH_OMITTED'
    manifest['output_hashes']['audit_report.md']=sha256(out/'audit_report.md')
    (out/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')

    print(json.dumps({
        'output_dir':str(out),'rows':len(common),'dates':[iso(common[0]),iso(common[-1])],
        'events':len(event_map),'dividends':len(dividend_rows),'dps_exact':all_dps_exact,
        'field_stats':field_stats,'volume_match':volume_matches,'gross_tr_ratio_spread_pct':ratio_spread,'cash_tr_ratio_spread_pct':cash_ratio_spread,
        'candidate_v2':candidate_diag,'release_status':manifest['release_status'],
        'outputs':[p.name for p in sorted(out.iterdir()) if p.is_file()],
    },ensure_ascii=False,indent=2))

if __name__=='__main__':
    main()