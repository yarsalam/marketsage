# CODAL evidence index — فولاد

This directory contains a structured, reviewable reconciliation record for the March 2023 capital increase:

- `FOOLAD-CODAL-SC-2023-03.json` links CODAL meeting decision tracing number `1003037`, CODAL registration notice tracing number `1004878`, the retained TSETMC SC observation and the existing Event Ledger identifier `EV-FOOLAD-2023-03`.
- The record keeps the extraordinary-meeting date (2023-03-15), legal-registration date (2023-03-16) and TSETMC `dEven` (2023-03-19) as separate milestones.
- Prior and new share counts and the increase amount match exactly across the CODAL registration evidence and TSETMC SC row.

## Source-byte custody

The original CODAL HTML, raw HTTP report responses, derived PDFs and scanned attachments remain in the owner's retained local acquisition archive. They are **not committed to this public repository**. Their SHA-256 digests and extraction/review status are recorded in the JSON reconciliation record. In particular, raw report responses must not be replaced by derived PDFs: the raw responses include trailing server-error bytes after the PDF EOF marker.

The two-page meeting-minutes attachment and one-page registration-certificate attachment have now been OCR-transcribed page-by-page with Tesseract Persian (`fas`, PSM 11). Mean word-confidence scores were 80.48 and 75.80 for the minutes pages, and 76.33 for the registration certificate page. These are engine confidence estimates, not correctness probabilities. Numeric fields and dates still require human visual verification against the immutable scans; the OCR transcript is not certified. Personal ten-digit identifiers are redacted from the retained local OCR transcript.

## Review boundary

The JSON record is a research reconciliation, not an Event Ledger approval. Its link status is `STRONG_CORROBORATION_REQUIRES_EXPLICIT_REVIEW`; reviewer decision remains `PENDING`. Do not promote the Event Ledger row, alter V4 factor policy, mark a series accepted, or grant production approval from this record alone.

## V7 review bundle

The instrument-level review package is stored at
`../v7-review-bundle.json`. It links the retained CODAL source hashes,
TSETMC share-change snapshot and the existing Event Ledger event. Its five
V7 decisions are deliberately `INSUFFICIENT_EVIDENCE`; this package is
parseable and review-ready, but the EvidenceGate must reject it until a named
human reviewer completes the outstanding visual, event-link, date-mapping and
volume-factor checks. The bundle does not approve or promote the Event Ledger
event and does not authorize an adjusted series.
