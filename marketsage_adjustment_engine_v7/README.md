# MarketSage Adjustment Engine V7 — contracts and evidence gate

Status: research-only adjustment and total-return pipeline with manual evidence gates. It is not production-approved.

## V7.1 integrity hardening

The gate requires a PA observation for price factors and an SC observation for volume factors. The two source kinds are independent and are never interchangeable.

Approval requires manually verified decisions for EVENT_CLASSIFICATION, SOURCE_LINK, LEGAL_DATE_MAPPING, EVIDENCE_QUALITY, and the relevant factor dimension. Decision payloads are checked against the exact event type and source observation. The legal-date decision must point to exactly one typed FIRST_AFFECTED_SESSION date, and its evidence references must include the evidence attached to that typed date. Other legal dates (publication, meeting, record, ex-date, rights dates, registration and payment) remain distinct and are not silently substituted.

Decision supersession is validated for duplicate IDs, unknown targets, cross-subject/dimension references, unverified superseding decisions, forks and cycles. Last-write-wins is never used. Decision payloads are recursively frozen. Evidence IDs must resolve to hashed evidence objects.

Approved factor outputs retain event ID, instrument identity hash, exact source observation ID, approved first affected session, evidence hashes, decision ID and policy version. Raw provider tuples do not directly enter calculation engines.

## V7.2 cashflow evidence gate

The V7.2 cashflow gate separately approves a CODAL/issuer-evidenced cash dividend. It requires manually verified event classification, source link, evidence quality and CASHFLOW decisions, plus exactly one typed EX_DATE and PAYMENT_DATE. The approved output carries the instrument hash, source observation, decision ID and evidence hashes. PA and SC observations cannot be used as substitutes for cashflow evidence.

V7.2 currently supports only positive gross cash dividends denominated as IRR per share and paid to the investor. Toman-denominated values must be converted and explicitly reviewed before entry. Rights subscriptions, taxes, withholding, multiple payment tranches, foreign-currency conversion and non-cash distributions remain unsupported and must stay unapproved.

The V7.2 pipeline builds adjusted OHLCV research output from approved PA/SC factors and a research-only Total Return index when at least one approved cash dividend is present. It reinvests each dividend at the entitlement (ex-date) close and normalizes per-share cash amounts by later approved non-dividend price factors. Events with no linked PA/SC factor observation (except separately gated CASH_DIVIDEND events) now block the run; CODAL-only rights issues and other unsupported events cannot be silently skipped while a partial adjusted series is emitted. The legacy adjusted-close-only script is disabled because it could not calculate Total Return.

## Explicit corporate-action taxonomy

V7 resolves each event against an explicit taxonomy before considering any source factor. The currently wired paths are deliberately narrow:

- `CASH_DIVIDEND`: CODAL/issuer cashflow gate only.
- `CAPITAL_INCREASE`: existing PA and/or SC evidence gates, with independent human decisions for each factor. This does not infer whether the increase is paid, free, mixed, or rights-based.
- `RIGHTS_ISSUE`, `RIGHTS_SUBSCRIPTION`, `BONUS_ISSUE`, `STOCK_SPLIT`, `SHARE_CONSOLIDATION`, `MERGER`, `DEMERGER`, `SPIN_OFF`, `NON_CASH_DISTRIBUTION`, `TENDER_OFFER`, `SYMBOL_CHANGE`, `DELISTING` and `OTHER`: recognized taxonomy entries, but evidence-only/unsupported by the current calculation pipeline.

Unknown event labels and known-but-unsupported types fail before factor processing, even if a PA or SC observation is linked. A provider observation is not proof that the event's economic mechanics are understood. The taxonomy catalog is diagnostic metadata, not an event classifier: source text, OCR, provider codes or matching ratios must not automatically assign a legal event type.

## Explicit limitations

- The gate does not establish authenticity of the human reviewer or legal authenticity of a document; SHA-256 establishes byte identity/integrity only.
- It does not calculate provider factors or infer event relationships.
- Rights subscriptions, paid/free/mixed capital classification, taxes, withholding, multiple payment tranches, FX conversion and non-cash distributions remain unsupported and must block approval until implemented.
- It does not publish production data or promote accepted series.
- A manually verified decision is still only as sound as its cited evidence and review process.

Run:

    python3 -m unittest tests.test_v7_contracts -v
    python3 -m compileall -q marketsage_adjustment_engine_v7


## V7.3 capital-increase mechanics review

V7.3 adds a separate evidence gate for the documented funding composition of a
`CAPITAL_INCREASE`. The review accepts individually evidenced components from
cash contribution, receivables, retained earnings, reserves, revaluation
surplus, share premium or other documented sources. Component amounts must be
positive, denominated in IRR, and reconcile exactly to the declared total
increase. More than one source is represented as `MIXED`; the system does not
infer a mixed classification from a price ratio.

Every component must cite evidence IDs covered by the manually verified
`CAPITAL_INCREASE_MECHANICS` decision. The event classification, source link,
and evidence quality decisions remain separately required. The output preserves
instrument identity, source observation, decision ID and evidence hashes.

This review output is a research evidence artifact only. It does not establish
legal validity, calculate paid/free entitlement ratios, approve PA/SC factors,
or determine an adjustment factor. Integration as a mandatory prerequisite to
the V7 factor pipeline is a separate follow-up; until then, existing factor
approvals must not be interpreted as a complete funding-mechanics review.


### Mandatory V7 pipeline integration

For every `CAPITAL_INCREASE` event, the V7 pipeline now requires exactly one
linked CODAL or issuer-notice observation and a successful
`CAPITAL_INCREASE_MECHANICS` evidence review before accepting any PA/SC factor
for that event. The event's source-link decision must cover each linked
observation (using `observation_ids` when more than one source observation is
linked). The reviewed composition is emitted as
`reviewed-capital-increase-mechanics.json`, hashed in the pipeline manifest,
and included in research publication integrity checks. Missing, ambiguous or
unverified mechanics block the event and therefore block partial adjustment.

This is still not a legal opinion or a factor formula. It does not yet
distinguish the full economic mechanics of paid rights, subscription price,
rights trading, free shares, mixed allotments, or event-specific entitlement
dates. Those require additional typed contracts and independently reviewed
evidence before any such factor path can be enabled.


## V7.4 rights/subscription mechanics evidence review

V7.4 adds a standalone, research-only review for RIGHTS_ISSUE and
RIGHTS_SUBSCRIPTION events. It records offered rights shares, the entitlement
ratio, subscription price, nominal value, rights start/end dates and the
subscription deadline, each linked to CODAL/issuer evidence and a manually
verified decision. Date order and evidence coverage are checked. Registration
date is retained when independently typed and evidenced.

This gate is deliberately **not wired into the adjustment pipeline**:
RIGHTS_ISSUE and RIGHTS_SUBSCRIPTION remain evidence-only taxonomy paths and
cannot produce adjusted factors. It does not infer a theoretical ex-rights
price, rights market value, paid-up share count or final allotment. Those need
separate reviewed contracts for rights trading, payment/allotment and actual
registration, followed by independent factor methodology validation.


### V7.7 rights trading mechanics review
- Separately records the listed rights instrument symbol and instrument code, linked to the underlying corporate-action event.
- Requires manually verified event classification, source link, evidence quality, and rights-trading decisions, with CODAL/issuer evidence.
- Requires exactly one typed trading start and end date, both covered by the rights-trading decision and evidence registry.
- Publishes a research-only, hashed artifact. It does not merge the rights instrument into the underlying share series and does not approve any price or volume factor.

## V7.8 paid, free and mixed capital-increase allocation review

V7.8 adds a separate `CAPITAL_INCREASE_ALLOCATION` decision and immutable
research artifact. It records paid shares, free shares, total new shares,
entitlement ratio and (when paid shares exist) the IRR subscription price.
Paid and free quantities each require their own evidence references covered by
the manually verified allocation decision. Share counts must be non-negative
integers and paid plus free shares must reconcile exactly to total new shares.

The pipeline now requires this review in addition to the V7.3 funding-source
composition review for every `CAPITAL_INCREASE` event. It labels an allocation
as `PAID`, `FREE` or `MIXED` strictly from the separately evidenced share
quantities; it does not infer the classification from price ratios, PA/SC
factors or market prices. A paid component requires a positive subscription
price; a free-only allocation must not carry one.

The hashed `reviewed-capital-increase-allocation.json` artifact is included in
the manifest and research publication integrity checks. It is evidence-only:
`factor_approved` is always false. V7.8 does not yet calculate a theoretical
ex-rights price or approve an adjustment factor. Rights subscription, rights
trading and final registration remain separate evidence dimensions.
