# MarketSage Adjustment Engine V7 — contracts and evidence gate

Status: research foundation only. This package is not a price, volume, or total-return engine and is not production-approved.

## V7.1 integrity hardening

The gate requires a PA observation for price factors and an SC observation for volume factors. The two source kinds are independent and are never interchangeable.

Approval requires manually verified decisions for EVENT_CLASSIFICATION, SOURCE_LINK, LEGAL_DATE_MAPPING, EVIDENCE_QUALITY, and the relevant factor dimension. Decision payloads are checked against the exact event type and source observation. The legal-date decision must point to exactly one typed FIRST_AFFECTED_SESSION date, and its evidence references must include the evidence attached to that typed date. Other legal dates (publication, meeting, record, ex-date, rights dates, registration and payment) remain distinct and are not silently substituted.

Decision supersession is validated for duplicate IDs, unknown targets, cross-subject/dimension references, unverified superseding decisions, forks and cycles. Last-write-wins is never used. Decision payloads are recursively frozen. Evidence IDs must resolve to hashed evidence objects.

Approved factor outputs retain event ID, instrument identity hash, exact source observation ID, approved first affected session, evidence hashes, decision ID and policy version. Raw provider tuples do not directly enter calculation engines.

## V7.2 cashflow evidence gate

The V7.2 cashflow gate separately approves a CODAL/issuer-evidenced cash dividend. It requires manually verified event classification, source link, evidence quality and CASHFLOW decisions, plus exactly one typed EX_DATE and PAYMENT_DATE. The approved output carries the instrument hash, source observation, decision ID and evidence hashes. PA and SC observations cannot be used as substitutes for cashflow evidence.

V7.2 currently supports only positive gross cash dividends denominated as IRR per share and paid to the investor. Toman-denominated values must be converted and explicitly reviewed before entry. Rights subscriptions, taxes, withholding, multiple payment tranches, foreign-currency conversion and non-cash distributions remain unsupported and must stay unapproved.

The V7.2 pipeline builds a research-only Total Return index when at least one approved cash dividend is present. It reinvests each dividend at the entitlement (ex-date) close, normalizes per-share cash amounts by later approved non-dividend price factors, and rejects a cashflow event if the same event is already represented by a price factor. The index is not emitted when no approved cashflows exist. The legacy adjusted-close-only script is disabled because it could not calculate Total Return.

## Explicit limitations

- The gate does not establish authenticity of the human reviewer or legal authenticity of a document; SHA-256 establishes byte identity/integrity only.
- It does not calculate provider factors or infer event relationships.
- It does not yet provide a separate approved cashflow gate.
- It does not calculate adjusted OHLCV, normalized volume, Total Return, or publish production data.
- A manually verified decision is still only as sound as its cited evidence and review process.

Run:

    python3 -m unittest tests.test_v7_contracts -v
    python3 -m compileall -q marketsage_adjustment_engine_v7
