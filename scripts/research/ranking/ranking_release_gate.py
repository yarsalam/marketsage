#!/usr/bin/env python3
"""MarketSage ranking-release gate -- offline, never reads market data.

Question it answers: "may rankings / investment recommendations go live?"

It does NOT decide that by itself.  It checks that the evidence and the human
sign-offs exist, computes the one statistic that can be computed (an upper bound
on the corporate-action error rate, from the reviewed event ledger) and, only if
every gate passes, writes ranking_release_authorization.json.  The app must refuse
to serve rankings unless `verify` succeeds (fail-closed).

  init         create policy.json + release_decisions.json templates
  lock-policy  freeze policy.json  (do this BEFORE reviewing any event)
  status       evaluate every gate; exit 0 only if all of them pass
  release      status + write the authorization file when everything passes
  verify       re-check an existing authorization (input hashes, expiry)
"""
from __future__ import annotations

import argparse
import csv
import getpass
import hashlib
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "marketsage.release_gate.v1"
DEFAULT_DIR = Path.home() / "marketsage-data" / "release-gates"
AUTH_NAME = "ranking_release_authorization.json"
ACCEPTED = {"ACCEPTED", "ACCEPTED_WITH_LIMITS"}
PERMITS = ["historical_collection", "durable_storage", "commercial_use",
           "derived_features", "model_training", "publish_derived_rankings"]
GAP_CLASSES = {"official_non_trading_day", "market_holiday", "suspension",
               "ipo_listing_boundary", "delisting", "provider_omission", "unknown"}
NEEDS_EVIDENCE = GAP_CLASSES - {"provider_omission", "unknown"}

ALIASES = {  # role -> column names accepted by `init` auto-detection
    "verdict": ["verdict", "review_verdict", "reviewer_verdict", "review_status", "reconciliation_verdict"],
    "sample_type": ["sample_type", "sample_kind", "selection", "selection_type", "sample_source",
                    "sample_group", "review_group", "selection_reason"],
    "reviewer": ["reviewer", "reviewed_by"],
    "document_url": ["document_url", "official_document_url", "evidence_url", "disclosure_url",
                     "source_document_url"],
    "resolution": ["resolution", "discrepancy_resolution", "resolution_note"],
}

# verdict vocabulary (already in `norm` form).  Persian spellings are accepted too.
VERDICTS = {
    "match": {"match", "matched", "ok", "confirmed", "مطابق", "تایید", "تاییدشد"},
    "mismatch": {"mismatch", "mismatched", "discrepancy", "wrong", "مغایر", "نامطابق", "اشتباه"},
    "unverifiable": {"unverifiable", "unknown", "nodocument", "غیرقابلتایید", "نامشخص", "بدونمدرک"},
}


def default_policy() -> dict:
    return {
        "schema": SCHEMA + ".policy",
        "scope": "ranking_and_investment_recommendation",
        "a1": {"random_marker": "random", "min_random_reviewed": 300,
               "max_error_upper_bound": 0.02, "max_unverifiable_share": 0.10, "confidence": 0.95},
        "a2": {"max_unknown_share": 0.02, "max_provider_omission_share": 0.05},
        "a3": {"required_permits": PERMITS},
        "a4": {"return_types": ["price", "total"]},
        "a5": {"min_decision_dates": 24, "min_rank_ic_tstat": 2.0,
               "min_net_excess_return_annualized": 0.0},
        "legal": {"required": True},
        "authorization_valid_days": 90,
    }


def signoff_block() -> dict:
    return {"status": "PENDING", "decided_by": "", "decided_at": "", "limits": "", "evidence_files": []}


def decisions_template(ledger: str = "", columns: dict | None = None) -> dict:
    cols = {"verdict": "verdict", "sample_type": "sample_type", "reviewer": "reviewer",
            "document_url": "document_url", "resolution": "resolution"}
    cols.update({k: v for k, v in (columns or {}).items() if v})
    return {
        "schema": SCHEMA + ".decisions",
        "A1": {**signoff_block(), "ledger_csv": ledger, "columns": cols},
        "A2": {**signoff_block(), "gap_ledger_csv": ""},
        "A3": {**signoff_block(), "permits": {k: None for k in PERMITS}},
        "A4": {**signoff_block(), "return_semantics": {
            "return_type": "", "price_adjustment": "", "dividends_included": None,
            "volume_adjusted": None, "currency_unit": ""}},
        "A5": {**signoff_block(), "protocol_file": "", "protocol_sha256": "",
               "protocol_frozen_at": "", "results_file": ""},
        "LEGAL": {**signoff_block(), "jurisdictions": []},
    }


# ----------------------------------------------------------------- helpers
def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_dt(s):
    try:
        dt = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def jload(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def jdump(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def resolve(base: Path, p) -> Path:
    q = Path(str(p)).expanduser()
    return q if q.is_absolute() else base / q


def read_csv(path: Path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        header = list(rd.fieldnames or [])
        rows = list(rd)
    return header, rows


def norm(s) -> str:
    s = str(s if s is not None else "").strip().lower()
    for a, b in (("ي", "ی"), ("ك", "ک"), ("أ", "ا"), ("\u200c", ""), (" ", ""), ("_", ""), ("-", "")):
        s = s.replace(a, b)
    return s


def verdict_of(raw):
    n = norm(raw)
    for name, tokens in VERDICTS.items():
        if n in tokens:
            return name
    return None


def truthy(raw) -> bool:
    return norm(raw) in {"1", "true", "yes", "y", "t", "بله", "درست"}


def cp_upper(k: int, n: int, conf: float = 0.95) -> float:
    """One-sided Clopper-Pearson upper bound for a proportion (k events in n trials)."""
    if n <= 0 or k >= n:
        return 1.0
    alpha = 1.0 - conf

    def cdf(p):  # P(X <= k), X ~ Binomial(n, p)
        tot = 0.0
        for i in range(k + 1):
            lp = (math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
                  + i * math.log(p) + (n - i) * math.log1p(-p))
            tot += math.exp(lp)
        return tot

    lo, hi = k / n, 1.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def check_signoff(d: dict, base: Path, ev: dict, need_files: bool = True) -> list:
    r = []
    st = str(d.get("status", "")).strip().upper()
    if st not in ACCEPTED:
        r.append(f"status is {st or 'EMPTY'} (needs ACCEPTED or ACCEPTED_WITH_LIMITS)")
    if not str(d.get("decided_by", "")).strip():
        r.append("decided_by is empty")
    dt = parse_dt(d.get("decided_at"))
    if dt is None:
        r.append("decided_at is not an ISO date")
    elif dt > now() + timedelta(minutes=5):
        r.append("decided_at is in the future")
    if st == "ACCEPTED_WITH_LIMITS" and not str(d.get("limits", "")).strip():
        r.append("ACCEPTED_WITH_LIMITS needs a non-empty 'limits' text")
    files = d.get("evidence_files") or []
    if need_files and not files:
        r.append("evidence_files is empty")
    for fp in files:
        p = resolve(base, fp)
        if p.is_file():
            ev[str(p)] = sha256(p)
        else:
            r.append(f"evidence file missing: {p}")
    return r


# ------------------------------------------------------------------- gates
def eval_a1(d: dict, pol: dict, base: Path, ev: dict):
    r, det = [], {}
    p = pol["a1"]
    s = str(d.get("ledger_csv") or "").strip()
    if not s:
        return ["ledger_csv is empty (run `init --sample-dir <dir>` or set it)"], det
    path = resolve(base, s)
    if not path.is_file():
        return [f"ledger not found: {path}"], det
    header, rows = read_csv(path)
    ev[str(path)] = sha256(path)
    low = {h.strip().lower(): h for h in header}
    cols = d.get("columns") or {}

    def col(role, required):
        want = str(cols.get(role) or "").strip().lower()
        real = low.get(want)
        if real is None and required:
            r.append(f"column for '{role}' not found (configured {want!r}); header = {header}")
        return real

    cv, cr, cd = col("verdict", True), col("reviewer", True), col("document_url", True)
    ct, cf, cres = col("sample_type", False), col("random_flag", False), col("resolution", False)
    if ct is None and cf is None:
        r.append("need a 'sample_type' (or 'random_flag') column to tell random rows from targeted rows")
    if r:
        return r, det

    marker = norm(p["random_marker"])

    def is_random(row):
        return truthy(row.get(cf)) if cf else marker in norm(row.get(ct))

    m = k = u = n_rand = t_rev = 0
    invalid, t_unres = [], []
    for line, row in enumerate(rows, start=2):
        rand = is_random(row)
        n_rand += rand
        v = verdict_of(row.get(cv))
        if v is None:
            continue  # not reviewed yet
        has_rev = bool(str(row.get(cr) or "").strip())
        has_doc = bool(str(row.get(cd) or "").strip())
        if not has_rev or (v in ("match", "mismatch") and not has_doc):
            invalid.append(line)
            continue
        if rand:
            m += v == "match"
            k += v == "mismatch"
            u += v == "unverifiable"
        else:
            t_rev += 1
            if v == "mismatch" and not (cres and str(row.get(cres) or "").strip()):
                t_unres.append(line)

    n_ver, n_rev = m + k, m + k + u
    unv = u / n_rev if n_rev else 1.0
    bound = cp_upper(k, n_ver, p["confidence"]) if n_ver else 1.0
    det = {"random_rows": n_rand, "random_reviewed": n_rev, "mismatch": k, "unverifiable": u,
           "error_upper_bound": round(bound, 4), "targeted_reviewed": t_rev}
    if n_rev < p["min_random_reviewed"]:
        r.append(f"random sample reviewed {n_rev}/{p['min_random_reviewed']} "
                 f"(ledger rows marked random: {n_rand})")
    if invalid:
        r.append(f"{len(invalid)} reviewed rows lack reviewer/document_url (ledger lines {invalid[:5]})")
    if unv > p["max_unverifiable_share"]:
        r.append(f"unverifiable share {unv:.1%} > {p['max_unverifiable_share']:.1%}")
    if n_ver and bound > p["max_error_upper_bound"]:
        r.append(f"error-rate upper bound {bound:.2%} > {p['max_error_upper_bound']:.2%} "
                 f"({k} mismatches in {n_ver} verifiable random events)")
    if t_unres:
        r.append(f"{len(t_unres)} targeted mismatches without a resolution (lines {t_unres[:5]})")
    return r, det


def eval_a2(d: dict, pol: dict, base: Path, ev: dict):
    r, det = [], {}
    s = str(d.get("gap_ledger_csv") or "").strip()
    if not s:
        return ["gap_ledger_csv is empty (columns needed: class, evidence_ref)"], det
    path = resolve(base, s)
    if not path.is_file():
        return [f"gap ledger not found: {path}"], det
    header, rows = read_csv(path)
    ev[str(path)] = sha256(path)
    low = {h.strip().lower(): h for h in header}
    if "class" not in low or "evidence_ref" not in low:
        return [f"gap ledger needs columns 'class' and 'evidence_ref'; header = {header}"], det
    cc, ce = low["class"], low["evidence_ref"]
    counts = {c: 0 for c in GAP_CLASSES}
    bad = noev = 0
    for row in rows:
        c = norm(row.get(cc))
        if c not in {norm(x) for x in GAP_CLASSES}:
            bad += 1
            continue
        key = next(x for x in GAP_CLASSES if norm(x) == c)
        counts[key] += 1
        if key in NEEDS_EVIDENCE and not str(row.get(ce) or "").strip():
            noev += 1
    total = len(rows)
    det = {"rows": total, **{k: v for k, v in counts.items() if v}}
    if total == 0:
        r.append("gap ledger is empty")
        return r, det
    if bad:
        r.append(f"{bad} rows have a class outside {sorted(GAP_CLASSES)}")
    if noev:
        r.append(f"{noev} resolved gaps have no evidence_ref (official calendar / disclosure)")
    pa = pol["a2"]
    if counts["unknown"] / total > pa["max_unknown_share"]:
        r.append(f"unknown share {counts['unknown'] / total:.1%} > {pa['max_unknown_share']:.1%}")
    if counts["provider_omission"] / total > pa["max_provider_omission_share"]:
        r.append(f"provider_omission share {counts['provider_omission'] / total:.1%} "
                 f"> {pa['max_provider_omission_share']:.1%}")
    return r, det


def eval_a3(d: dict, pol: dict):
    permits = d.get("permits") or {}
    missing = [k for k in pol["a3"]["required_permits"] if permits.get(k) is not True]
    return ([f"not confirmed in writing (null/false = not accepted): {', '.join(missing)}"]
            if missing else []), {}


def eval_a4(d: dict, pol: dict):
    r, rs = [], d.get("return_semantics") or {}
    if rs.get("return_type") not in pol["a4"]["return_types"]:
        r.append(f"return_type must be one of {pol['a4']['return_types']}")
    for k in ("price_adjustment", "currency_unit"):
        if not str(rs.get(k) or "").strip():
            r.append(f"return_semantics.{k} is empty")
    for k in ("dividends_included", "volume_adjusted"):
        if not isinstance(rs.get(k), bool):
            r.append(f"return_semantics.{k} must be true/false")
    return r, {}


def eval_a5(d: dict, pol: dict, base: Path, ev: dict):
    r, det = [], {}
    pa = pol["a5"]
    pf, rf = str(d.get("protocol_file") or "").strip(), str(d.get("results_file") or "").strip()
    want = str(d.get("protocol_sha256") or "").strip().lower()
    if not pf or not rf or not want:
        return ["protocol_file, protocol_sha256 and results_file must all be set"], det
    ppath, rpath = resolve(base, pf), resolve(base, rf)
    if not ppath.is_file():
        r.append(f"protocol file missing: {ppath}")
    else:
        ev[str(ppath)] = sha256(ppath)
        if ev[str(ppath)] != want:
            r.append("protocol file does not match protocol_sha256 (protocol changed after freezing)")
    if not rpath.is_file():
        return r + [f"results file missing: {rpath}"], det
    ev[str(rpath)] = sha256(rpath)
    try:
        res = jload(rpath)
    except ValueError:
        return r + ["results file is not valid JSON"], det
    if str(res.get("protocol_sha256", "")).lower() != want:
        r.append("results were produced under a different protocol_sha256")
    frozen, made = parse_dt(d.get("protocol_frozen_at")), parse_dt(res.get("generated_utc"))
    if frozen is None or made is None:
        r.append("protocol_frozen_at (decisions) and generated_utc (results) must be ISO timestamps")
    elif made < frozen:
        r.append("results are older than the protocol freeze (results must come AFTER the freeze)")
    try:
        n, t, x = (float(res["n_decision_dates"]), float(res["rank_ic_tstat"]),
                   float(res["net_excess_return_annualized"]))
    except (KeyError, TypeError, ValueError):
        return r + ["results need numeric n_decision_dates, rank_ic_tstat, net_excess_return_annualized"], det
    det = {"decision_dates": int(n), "rank_ic_tstat": t, "net_excess": x}
    if n < pa["min_decision_dates"]:
        r.append(f"only {int(n)} holdout decision dates (< {pa['min_decision_dates']})")
    if t < pa["min_rank_ic_tstat"]:
        r.append(f"rank-IC t-stat {t:.2f} < {pa['min_rank_ic_tstat']}")
    if x <= pa["min_net_excess_return_annualized"]:
        r.append(f"net excess return {x:.2%} <= {pa['min_net_excess_return_annualized']:.2%}")
    return r, det


# --------------------------------------------------------------- evaluation
def evaluate(gdir: Path) -> dict:
    res = {"gates": [], "inputs": {}, "limits": {}}

    def add(name, reasons, details=None):
        res["gates"].append({"gate": name, "result": "FAIL" if reasons else "PASS",
                             "reasons": reasons, "details": details or {}})

    pol_p, lock_p, dec_p = gdir / "policy.json", gdir / "policy.lock.json", gdir / "release_decisions.json"
    if not pol_p.is_file() or not dec_p.is_file():
        add("SETUP", [f"policy.json / release_decisions.json missing in {gdir} (run `init`)"])
        return res
    pol, dec = jload(pol_p), jload(dec_p)
    for p in (pol_p, lock_p, dec_p):
        if p.is_file():
            res["inputs"][str(p)] = sha256(p)

    r = []
    if not lock_p.is_file():
        r.append("policy is not locked: read policy.json, then run `lock-policy --reason ...` "
                 "BEFORE reviewing any event")
    elif jload(lock_p).get("policy_sha256") != sha256(pol_p):
        r.append("policy.json changed since it was locked (record it with `lock-policy --reason ...`)")
    add("POLICY", r)

    ev = res["inputs"]
    plan = [("A1", lambda d: eval_a1(d, pol, gdir, ev), False),
            ("A2", lambda d: eval_a2(d, pol, gdir, ev), True),
            ("A3", lambda d: eval_a3(d, pol), True),
            ("A4", lambda d: eval_a4(d, pol), True),
            ("A5", lambda d: eval_a5(d, pol, gdir, ev), True)]
    for name, fn, need_files in plan:
        d = dec.get(name) or {}
        reasons, det = fn(d)
        reasons = reasons + check_signoff(d, gdir, ev, need_files=need_files)
        add(name, reasons, det)
        if str(d.get("status", "")).upper() == "ACCEPTED_WITH_LIMITS" and d.get("limits"):
            res["limits"][name] = d["limits"]

    d = dec.get("LEGAL") or {}
    if pol["legal"]["required"]:
        reasons = check_signoff(d, gdir, ev)
        if not d.get("jurisdictions"):
            reasons.append("jurisdictions is empty (where will rankings be published / who will read them?)")
        add("LEGAL", reasons)
        if str(d.get("status", "")).upper() == "ACCEPTED_WITH_LIMITS" and d.get("limits"):
            res["limits"]["LEGAL"] = d["limits"]
    else:
        add("LEGAL", [], {"note": "not required by the locked policy"})
    return res


def print_status(res: dict, verbose: bool) -> None:
    w = max(len(g["gate"]) for g in res["gates"])
    for g in res["gates"]:
        print(f"{g['gate']:<{w}}  {g['result']}")
        if g["details"]:
            print("    " + ", ".join(f"{k}={v}" for k, v in g["details"].items()))
        shown = g["reasons"] if verbose else g["reasons"][:3]
        for x in shown:
            print(f"    - {x}")
        if len(g["reasons"]) > len(shown):
            print(f"    (+{len(g['reasons']) - len(shown)} more; use -v)")


# ----------------------------------------------------------------- commands
def cmd_status(gdir: Path, verbose=False, as_json=False, release=False) -> int:
    res = evaluate(gdir)
    open_gates = [g["gate"] for g in res["gates"] if g["result"] != "PASS"]
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"MarketSage ranking-release gate  ({gdir})")
        print_status(res, verbose)
        print("RESULT: " + ("ALL GATES PASS" if not open_gates
                            else f"NOT AUTHORIZED - open: {', '.join(open_gates)}"))
    if open_gates:
        if release:
            print("authorization NOT written.")
        return 1
    if release:
        pol = jload(gdir / "policy.json")
        exp = now() + timedelta(days=int(pol.get("authorization_valid_days", 90)))
        auth = {"schema": SCHEMA + ".authorization", "scope": pol["scope"],
                "authorized_at_utc": iso(now()), "expires_utc": iso(exp),
                "limits": res["limits"],
                "gates": {g["gate"]: {"result": g["result"], "details": g["details"]} for g in res["gates"]},
                "inputs_sha256": res["inputs"], "script_sha256": sha256(Path(__file__))}
        jdump(gdir / AUTH_NAME, auth)
        print(f"AUTHORIZED: wrote {gdir / AUTH_NAME} (expires {iso(exp)})")
    return 0


def cmd_verify(gdir: Path, as_json=False) -> int:
    p, problems, exp, limits = gdir / AUTH_NAME, [], None, {}
    if not p.is_file():
        problems.append("no authorization file")
    else:
        a = jload(p)
        limits = a.get("limits", {})
        exp = parse_dt(a.get("expires_utc"))
        if exp is None or exp <= now():
            problems.append("authorization expired (or has no expiry)")
        inputs = a.get("inputs_sha256") or {}
        if not inputs:
            problems.append("authorization lists no inputs")
        for path, h in inputs.items():
            q = Path(path)
            if not q.is_file():
                problems.append(f"input missing: {path}")
            elif sha256(q) != h:
                problems.append(f"input changed since authorization: {path}")
    out = {"valid": not problems, "problems": problems, "limits": limits,
           "expires_utc": iso(exp) if exp else None}
    print(json.dumps(out, ensure_ascii=False, indent=2) if as_json
          else ("VALID until " + str(out["expires_utc"]) if not problems
                else "INVALID:\n  - " + "\n  - ".join(problems)))
    return 0 if not problems else 1


def cmd_lock(gdir: Path, reason: str) -> int:
    pol_p, lock_p = gdir / "policy.json", gdir / "policy.lock.json"
    if not pol_p.is_file():
        print("policy.json missing: run `init` first", file=sys.stderr)
        return 2
    try:
        who = getpass.getuser()
    except Exception:  # noqa: BLE001
        who = "unknown"
    old = jload(lock_p).get("policy_sha256") if lock_p.is_file() else None
    new = sha256(pol_p)
    jdump(lock_p, {"policy_sha256": new, "locked_at_utc": iso(now()), "locked_by": who, "reason": reason})
    with open(gdir / "policy_history.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": iso(now()), "by": who, "reason": reason, "old": old, "new": new}) + "\n")
    print(f"policy locked: sha256={new[:16]}...  reason={reason!r}")
    return 0


def cmd_init(gdir: Path, sample_dir: str | None) -> int:
    gdir.mkdir(parents=True, exist_ok=True)
    made, ledger, cols = [], "", {}
    if sample_dir:
        best = None
        for p in sorted(Path(sample_dir).expanduser().rglob("*.csv")):
            try:
                header, rows = read_csv(p)
            except Exception:  # noqa: BLE001
                continue
            score = (any(w in p.name.lower() for w in ("union", "ledger")), len(rows))
            if best is None or score > best[0]:
                best = (score, p, header, len(rows))
        if best:
            ledger = str(best[1])
            low = {h.strip().lower(): h for h in best[2]}
            cols = {role: next((low[n] for n in names if n in low), "") for role, names in ALIASES.items()}
            print(f"A1 ledger: {best[1]}  ({best[3]} rows)")
            for role, real in cols.items():
                print(f"  {role:<13} -> {real or 'NOT FOUND'}")
            if not cols["verdict"]:
                print("  add a column `verdict` (match / mismatch / unverifiable; "
                      "Persian مطابق / مغایر / غیرقابل‌تأیید also accepted) and fill it while reviewing")
        else:
            print(f"no CSV found under {sample_dir}")
    for name, obj in (("policy.json", default_policy()),
                      ("release_decisions.json", decisions_template(ledger, cols))):
        if (gdir / name).exists():
            print(f"kept existing {name}")
        else:
            jdump(gdir / name, obj)
            made.append(name)
    print(f"created in {gdir}: {', '.join(made) or 'nothing (all files already existed)'}")
    print("next: 1) read policy.json  2) lock-policy --reason ...  3) review events  "
          "4) fill release_decisions.json  5) status")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gates-dir", default=str(DEFAULT_DIR))
    sub = ap.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("init")
    pi.add_argument("--sample-dir", help="event-review-sample output dir (auto-detects the ledger CSV)")
    pl = sub.add_parser("lock-policy")
    pl.add_argument("--reason", required=True)
    for n in ("status", "release"):
        ps = sub.add_parser(n)
        ps.add_argument("-v", "--verbose", action="store_true")
        ps.add_argument("--json", action="store_true")
    pv = sub.add_parser("verify")
    pv.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    gdir = Path(a.gates_dir).expanduser()
    if a.cmd == "init":
        return cmd_init(gdir, a.sample_dir)
    if a.cmd == "lock-policy":
        return cmd_lock(gdir, a.reason)
    if a.cmd in ("status", "release"):
        return cmd_status(gdir, a.verbose, a.json, release=(a.cmd == "release"))
    return cmd_verify(gdir, a.json)


if __name__ == "__main__":
    sys.exit(main())
