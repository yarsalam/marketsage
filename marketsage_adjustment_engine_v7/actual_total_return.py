"""Generic source-verified, holder-level total-return engine.

Events are cash/share/receivable/rights-asset ledger movements. Positive
external_flow_irr means new investor capital contributed to the portfolio;
negative means a withdrawal. Internal dividends and rights-sale proceeds are
not external flows. Every event can be tied to a source reference and SHA-256.
"""
from __future__ import annotations

import math
import re
from bisect import bisect_left
from datetime import date
from typing import Iterable, Mapping, Sequence

_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_TOL = 1e-9


def _number(row: Mapping[str, object], key: str) -> float:
    value = row.get(key, 0)
    if value is None or str(value).strip() == "":
        return 0.0
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{key} must be finite")
    return result


def _iso(value: object, field: str) -> str:
    text = str(value).strip()
    try:
        return date.fromisoformat(text).isoformat()
    except Exception as exc:
        raise ValueError(f"{field} must be YYYY-MM-DD, got {text!r}") from exc


def _apply_event(state: dict, event: Mapping[str, object], close: float,
                 effective_session: str, require_verified: bool) -> dict:
    event_id = str(event.get("event_id", "")).strip()
    if not event_id:
        raise ValueError("Every actual cashflow event requires event_id")
    event_type = str(event.get("event_type", "")).strip()
    if not event_type:
        raise ValueError(f"Actual cashflow event {event_id} requires event_type")
    status = str(event.get("verification_status", "")).strip().upper()
    source_ref = str(event.get("source_ref", "")).strip()
    source_hash = str(event.get("source_sha256", "")).strip().lower()
    if require_verified:
        if status not in {"VERIFIED", "ACCEPTED"}:
            raise ValueError(f"Unverified actual cashflow event {event_id}: {status or 'missing status'}")
        if not source_ref or not _SHA256.fullmatch(source_hash):
            raise ValueError(f"Actual cashflow event {event_id} requires source_ref and SHA-256")

    cash_delta = _number(event, "cash_delta_irr")
    shares_delta = _number(event, "shares_delta")
    receivable_delta = _number(event, "receivable_delta_irr")
    rights_delta = _number(event, "rights_asset_delta_irr")
    external_flow = _number(event, "external_flow_irr")

    before = dict(state)
    state["cash"] += cash_delta + external_flow
    state["shares"] += shares_delta
    state["receivables"] += receivable_delta
    state["rights_assets"] += rights_delta

    if state["shares"] < -_TOL:
        raise ValueError(f"Negative share balance after {event_id}")
    if state["receivables"] < -_TOL:
        raise ValueError(f"Negative dividend receivable after {event_id}")
    if state["rights_assets"] < -_TOL:
        raise ValueError(f"Negative rights asset after {event_id}")
    state["shares"] = max(0.0, state["shares"])
    state["receivables"] = max(0.0, state["receivables"])
    state["rights_assets"] = max(0.0, state["rights_assets"])

    return {
        "event_id": event_id,
        "sequence": int(event.get("sequence") or 0),
        "event_type": event_type,
        "event_date": str(event.get("date", "")).strip(),
        "effective_chart_session": effective_session,
        "flow_timing": str(event.get("flow_timing", "end")).strip().lower(),
        "close_irr": close,
        "cash_delta_irr": cash_delta,
        "shares_delta": shares_delta,
        "receivable_delta_irr": receivable_delta,
        "rights_asset_delta_irr": rights_delta,
        "external_flow_irr": external_flow,
        "pre_shares": before["shares"],
        "post_shares": state["shares"],
        "pre_cash_irr": before["cash"],
        "post_cash_irr": state["cash"],
        "pre_receivables_irr": before["receivables"],
        "post_receivables_irr": state["receivables"],
        "pre_rights_asset_irr": before["rights_assets"],
        "post_rights_asset_irr": state["rights_assets"],
        "verification_status": status,
        "source_ref": source_ref,
        "source_sha256": source_hash,
    }


def build_actual_total_return_series(
    prices: Sequence[Mapping[str, object]],
    events: Sequence[Mapping[str, object]],
    *,
    initial_shares: float = 1.0,
    initial_cash_irr: float = 0.0,
    initial_receivables_irr: float = 0.0,
    initial_rights_asset_irr: float = 0.0,
    base_index: float = 100.0,
    require_verified: bool = True,
) -> tuple[list[dict], list[dict]]:
    """Build a holder-level actual-cashflow TWR index.

    Events on non-trading dates map to the first chart session on/after the
    event date. Start-of-session external contributions are added to the
    return denominator; end-of-session contributions are removed from the
    return numerator. Dividends, receivables, rights assets and share changes
    remain internal portfolio movements.
    """
    if not prices:
        raise ValueError("At least one daily price row is required")
    if initial_shares < 0 or initial_cash_irr < 0 or initial_receivables_irr < 0 or initial_rights_asset_irr < 0:
        raise ValueError("Initial portfolio balances cannot be negative")
    if base_index <= 0:
        raise ValueError("base_index must be positive")

    price_rows = []
    for row in prices:
        day = _iso(row.get("date"), "price date")
        close_value = row.get("close_raw_irr", row.get("close"))
        close = float(close_value)
        if not math.isfinite(close) or close <= 0:
            raise ValueError(f"Invalid close on {day}")
        price_rows.append({"date": day, "close": close})
    dates = [r["date"] for r in price_rows]
    if dates != sorted(dates) or len(set(dates)) != len(dates):
        raise ValueError("Price dates must be strictly increasing and unique")

    events_by_idx: dict[int, list[dict]] = {}
    event_dates = []
    for source_event in events:
        event = dict(source_event)
        event_date = _iso(event.get("date"), "event date")
        idx = bisect_left(dates, event_date)
        if idx >= len(dates):
            raise ValueError(f"Cashflow event {event.get('event_id')} is beyond the price snapshot")
        timing = str(event.get("flow_timing", "end")).strip().lower()
        if timing not in {"start", "end"}:
            raise ValueError(f"Invalid flow_timing for {event.get('event_id')}: {timing}")
        event["date"] = event_date
        event["flow_timing"] = timing
        event["effective_chart_session"] = dates[idx]
        events_by_idx.setdefault(idx, []).append(event)
        event_dates.append(event_date)

    for group in events_by_idx.values():
        group.sort(key=lambda e: (e["date"], int(e.get("sequence") or 0), str(e.get("event_id", ""))))

    state = {
        "shares": float(initial_shares),
        "cash": float(initial_cash_irr),
        "receivables": float(initial_receivables_irr),
        "rights_assets": float(initial_rights_asset_irr),
    }
    first_close = price_rows[0]["close"]
    previous_nav = (
        state["shares"] * first_close + state["cash"]
        + state["receivables"] + state["rights_assets"]
    )
    if previous_nav <= 0:
        raise ValueError("Initial portfolio NAV must be positive")
    index_value = float(base_index)
    daily_rows: list[dict] = []
    audit_rows: list[dict] = []

    for idx, price in enumerate(price_rows):
        close = price["close"]
        group = events_by_idx.get(idx, [])
        start_flow = 0.0
        end_flow = 0.0
        applied_ids = []

        for timing in ("start", "end"):
            if timing == "start":
                denominator = previous_nav
            else:
                denominator = previous_nav + start_flow
                if denominator <= 0:
                    raise ValueError(f"Non-positive TWR denominator on {price['date']}")
                # Start events are already reflected in state; mark holdings at
                # this session's close before applying end-of-session events.
                nav_before_end = (
                    state["shares"] * close + state["cash"]
                    + state["receivables"] + state["rights_assets"]
                )
            for event in group:
                if event["flow_timing"] != timing:
                    continue
                audit = _apply_event(state, event, close, price["date"], require_verified)
                audit_rows.append(audit)
                applied_ids.append(audit["event_id"])
                flow = audit["external_flow_irr"]
                if timing == "start":
                    start_flow += flow
                else:
                    end_flow += flow

        nav_after = (
            state["shares"] * close + state["cash"]
            + state["receivables"] + state["rights_assets"]
        )
        denominator = previous_nav + start_flow
        numerator = nav_after - end_flow
        if denominator <= 0 or numerator <= 0:
            raise ValueError(f"Non-positive TWR numerator/denominator on {price['date']}")
        factor = numerator / denominator
        if not math.isfinite(factor) or factor <= 0:
            raise ValueError(f"Invalid TWR factor on {price['date']}")
        index_value *= factor

        daily_rows.append({
            "date": price["date"],
            "close_irr": close,
            "portfolio_shares": state["shares"],
            "cash_irr": state["cash"],
            "dividend_receivable_irr": state["receivables"],
            "rights_asset_irr": state["rights_assets"],
            "portfolio_nav_irr": nav_after,
            "external_flow_start_irr": start_flow,
            "external_flow_end_irr": end_flow,
            "daily_twr_return": factor - 1.0,
            "actual_total_return_index_base_100": index_value,
            "event_ids_applied": "|".join(applied_ids),
        })
        previous_nav = nav_after

    if len(audit_rows) != len(events):
        raise AssertionError("Not every actual cashflow event was replayed")
    return daily_rows, audit_rows
