# FY1392 Foolad Dividend Reconciliation

- Instrument: فولاد / 46348559193224090
- Event: `EV-FOOLAD-2014-07`
- TSETMC event date: 2014-07-21 / 1393/04/30
- Review date: 2026-12-29
- Status: `PROVISIONAL — PRIMARY CODAL CHAIN UNRESOLVED`

## Executive result

The available evidence is internally consistent with declared FY1392 DPS of **660 IRR/share**, split in the working model into **313 IRR cash + 347 IRR reserved/allocated toward the following rights issue**. This split is **not independently proven by the primary signed CODAL notices in the currently accessible evidence**. Keep the 660 gross amount as a provisional declared-DPS candidate; keep 313/347 as a provisional allocation; do not promote either to source-verified status.

## Evidence actually available in the project/library review

1. The archived adjustment builder records:
   - `DPS_BY_DATE["20140721"] = (660, "1392", "PAYMENT_NOTICE_AND_AGM_TEXT_SUPPLIED")`
   - `DPS_CASH_RESERVED_BY_DATE["20140721"] = (313, 347)`
   - The script comments explicitly say original signed PDFs were not included in that archive.
2. The event inventory records TSETMC PriceAdjust reference prices of **3970 → 3310 IRR**, a difference of **660 IRR**. This is a market-feed cross-check, not an issuer-source substitute.
3. The capital-action ledger records the 2014-08-06 increase from **36B to 50B shares**, composed in the working model of **12.5B paid/rights-linked shares + 1.5B free shares**.
4. The paid component implies a subscription cash requirement per old share of:
   - paid ratio = 12.5 / 36 = 0.3472222222
   - at the explicitly assumed 1,000 IRR subscription price: **347.222222 IRR per old share**
   - compared with the provisional 347 IRR reserved amount, coverage is approximately **99.936%** (shortfall approximately **0.222222 IRR/share**).
5. The payment-schedule ledger cites a secondary reproduction of a company notice published 1393/05/06:
   - Saten page: https://saten.ir/30272/آگهی-پرداخت-سود-سهام-۹۳-شرکت-فولاد-مبارکه/
   - scanned image: https://www.boursenews.ir/files/fa/news/1393/5/6/60425_353.jpg
   - The ledger labels the schedule as **proposed**, and explicitly says it is not proof of actual payment. The secondary notice does not establish the final approved payment schedule or the 313/347 allocation by itself.

## Notice identifiers 175444 and 175511

A targeted search of the accessible project Library and the current GitHub branch did not locate source text, PDFs, attachments, or a correction relationship for identifiers **175444** and **175511**. GitHub code search on the default branch also returned no matching files. The earlier CODAL acquisition workflow failed at its first API request with a timeout and produced zero letters/downloads; that is a network-access failure, not evidence that the notices do not exist.

At this stage, their exact role (TracingNo, internal filing identifier, or another reference) and their relationship (original/amendment/independent filing) remain **unresolved**. Do not infer that 175511 supersedes 175444 until the CODAL metadata or original documents prove it.

## Reconciliation decision

| Claim | Current assessment | Allowed use |
|---|---|---|
| Gross FY1392 DPS = 660 IRR | Supported by supplied AGM text history and exact TSETMC PA delta; primary PDF/hash not currently attached to this evidence record | Provisional DPS input only |
| Cash allocation = 313 IRR | Supplied prior evidence; not reverified against signed CODAL notice in this review | Sensitivity only |
| Reserved allocation = 347 IRR | Supplied prior evidence; numerically corroborated by the 347.222 IRR/share theoretical paid-rights requirement | Sensitivity only |
| 175444 / 175511 chain | Source records not located in accessible project/library evidence | Unresolved; no supersedes relation |
| Actual dividend receipt | Proposed secondary payment schedule is not a receipt record | Not established |

## Model controls

- Do not change raw A0/A1 or the corporate-action ledger from this note.
- Do not silently rewrite DPS 660 as 313. Preserve gross declared DPS and cash/reserved components as separate fields.
- Do not count the 347 reserved allocation as cash dividend and also count the rights-funded shares as if they were free.
- The 1,000 IRR subscription price remains an explicit model assumption until primary evidence is attached.
- Keep Actual Total Return holder-level blocked pending entitlement/record date, final payment schedule, actual receipt or holder cash-flow evidence, rights exercise/sale outcome and realized rights value.
- Keep Adjusted Close, Price-only and Total Return as separate series.
- For same-date PA + SC events, apply PA price factor once; apply SC share ratio separately for volume/share-basis only.

## Next evidence operation

Resolve the CODAL records for 175444 and 175511 by obtaining their search metadata (issuer, title, tracing number, publish date, amendment status, LetterSerial) and then preserving both original and amended PDFs plus all attachments. Compute SHA-256 on the downloaded source bytes, record the exact URLs and metadata, and only then update the evidence ledger. If CODAL remains unreachable from GitHub-hosted runners, use the already authorized owner-side Iran-network acquisition path; do not substitute a secondary repost for the signed primary source.
