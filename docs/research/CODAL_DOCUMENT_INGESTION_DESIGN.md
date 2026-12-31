# CODAL document ingestion and evidence extraction design

Status: design specification; not an implementation or an event-approval policy.
Scope: CODAL corporate-action disclosures and their attachments.

## 1. Problem statement

A CODAL disclosure is not one predictable text file. The current collector may encounter report HTML, PDF, JPEG/PNG/GIF/TIFF images, ZIP containers, OLE containers, and attachment links whose URL or filename does not reliably describe the returned bytes. A PDF may contain selectable text, scanned page images, or a mixture of both. An image attachment may itself be the only copy of a signed notice or table.

The acquisition layer must therefore preserve and identify bytes. A separate document-processing layer must extract text and tables while preserving page-level provenance. Neither successful download, file-type detection, text extraction, nor OCR is evidence that an economic/legal event has been correctly classified.

## 2. Current implementation boundary (CODAL collector v2.0.5)

The current file is `scripts/research/adjustment/acquisition/download_codal_corporate_actions.py`.

Verified current behavior:
- `detect_payload` identifies PDF by `%PDF-` and checks for `%%EOF`.
- It detects JPEG, PNG, GIF, TIFF, ZIP-container and OLE-container signatures; HTML is detected from leading markup and checked for common challenge/error text.
- The response's actual bytes are inspected; URL extension and HTTP content-type are not treated as authoritative.
- `content_filename` chooses an extension for recognized payload types, including when the server's filename/URL extension is misleading.
- Exact downloaded bytes are retained and SHA-256 recorded. Suspect HTML/challenge/error bodies and incomplete PDFs are not silently accepted as ordinary attachments.
- Attachment discovery scans the report/attachment HTML and inline JavaScript for explicit download routes and known file extensions, then restricts downloads to CODAL hosts.
- Manifests preserve per-file status, validation metadata, URL, path, byte count and hash; resume reuses files only after hash verification.

Current gaps:
- A PDF signature and EOF do not tell us whether the PDF has a text layer or is image-only/scanned.
- Image signatures prove the image container only; no OCR or semantic extraction is performed.
- ZIP and OLE are currently identified as containers, not safely unpacked and recursively inventoried.
- No normalized page/text/table representation with source coordinates is produced.
- No OCR confidence, page image reference, extraction review queue, or human-confirmed claim is emitted.
- A downloaded document is raw evidence only. The collector does not classify an event or approve an Event Ledger row.

## 3. Target pipeline

Keep these stages independent and restartable. Every stage consumes immutable inputs and writes versioned outputs; a parser upgrade must not mutate the original source bytes.

### Stage A — acquisition and immutable source record

For each report and attachment, persist:
- CODAL URL and resolved final URL; request/response timestamps and HTTP status.
- Symbol query, report serial/tracing number, issuer/title/date metadata returned by CODAL.
- Original filename, Content-Disposition, HTTP content-type and content-length when present.
- Detected byte type, signature/validation status, byte count and SHA-256.
- Exact raw response bytes; any repaired/derived file is a separate artifact with its own hash and a pointer to the raw response.

Do not infer issuer identity from the search query alone. Cross-check ticker, issuer and instrument identifiers against the maintained instrument identity record.

### Stage B — container and media inspection

Use magic bytes first, MIME and filename as secondary hints. Record mismatches rather than hiding them.

Supported initial types:
- HTML/HTM: preserve original HTML; parse visible text, tables, links and embedded JSON/JavaScript metadata.
- PDF: validate container; inspect page count, page dimensions, text-layer density and embedded images page by page.
- JPEG/PNG/TIFF/GIF: validate/decode image dimensions and pixel count; retain original image bytes.
- ZIP: inventory entries before extraction; enforce file-count, expanded-size and nesting limits; reject path traversal and suspicious entries.
- OLE: identify as a compound document and route only to a controlled, read-only parser if support is later added. Never execute embedded macros or scripts.
- Unknown: preserve as raw bytes and mark `UNSUPPORTED_OR_UNKNOWN`; do not rename it to a trusted document type.

A PDF with no usable text layer is not a failed download. Mark it `OCR_REQUIRED` and route each page to image processing. Mixed PDFs may use text extraction on some pages and OCR on others.

### Stage C — text, table and OCR extraction

Produce one page record per source page. For each page:
- Extract native PDF/HTML text when available.
- Detect low/empty text pages and image-only pages.
- Render/OCR only the pages that need it; retain rendered page image references.
- For image attachments, OCR the image directly.
- Extract tables as rows/cells where possible; preserve cell order, row/column coordinates and page geometry.
- Keep raw extracted text exactly as emitted by the parser/OCR engine. Store a separate normalized Persian/Arabic comparison field (for example ي→ی and ك→ک); never overwrite the raw text.
- Record parser name/version, OCR engine/model/version, language configuration (Persian `fas` and English `eng` where supported), confidence values, warnings and failure reasons.

OCR output is a candidate transcription, not a verified fact. Low-confidence numeric values, dates, ratios, amounts, share counts and negation/condition words must be escalated for human review. Preserve decimal separators, Persian/Arabic digits, units and currency context before normalization.

### Stage D — normalized evidence bundle

The output should be machine-readable and stable across parser versions. Suggested shape:

```json
{
  "schema_version": "1.0",
  "document_id": "codal:<letter-serial>:<source-sha256>",
  "issuer": {"ticker": "فولاد", "name": "فولاد مباركه اصفهان"},
  "codal": {"letter_serial": "...", "title": "...", "publish_date": "...", "url": "..."},
  "source": {"raw_path": "...", "sha256": "...", "detected_type": "pdf"},
  "extraction": {"status": "OCR_REQUIRED|TEXT_EXTRACTED|PARTIAL|FAILED", "toolchain": []},
  "pages": [
    {
      "page": 1,
      "method": "native_pdf_text|ocr|html",
      "raw_text": "...",
      "normalized_text": "...",
      "confidence": null,
      "tables": [],
      "warnings": []
    }
  ],
  "claims": [],
  "review": {"status": "PENDING", "reviewer": null}
}
```

Each claim must point back to one or more exact evidence locations: document ID, page, text span or table cell, and source hash. A claim without a traceable source location cannot support event reconciliation.

### Stage E — event claim extraction (not event approval)

Extract candidate claims into a typed schema, not directly into the Event Ledger. Candidate fields include:
- event kind: dividend/distribution, capital increase, rights offering, merger/demerger, buyback, symbol/instrument change, other/unknown;
- board/shareholder meeting date, approval date, publication date, registration/effective date, ex-date and payment date as separate fields;
- capital before/after, nominal value, share count, rights ratio, subscription price, cash amount, dividend per share, funding source and eligibility/conditions;
- issuer identity, fiscal period, relevant security class and affected holders;
- explicit source page/cell references and extraction confidence.

Do not collapse different dates into a single event date. Do not infer a funding source, paid/free/mixed capital split, or shareholder entitlement from a change in share count alone.

### Stage F — reconciliation and human decision

Link candidate claims to TSETMC PA/SC observations and the canonical Event Ledger using multiple independent attributes:
- issuer and instrument identity;
- CODAL letter serial and report title;
- event/approval/effective dates (not date match alone);
- event type and terms;
- share/price/ratio/amount consistency;
- corroborating disclosures and contradictions.

The review decision must be explicit and versioned, for example `PENDING`, `SUPPORTED`, `CONFLICTED`, `INSUFFICIENT_EVIDENCE`, `REJECTED`. Record reviewer, timestamp, rationale, evidence IDs and policy version. Only an authorized, reviewed decision may update the Event Ledger. V4 may consume only the approved ledger snapshot; raw OCR output must never be treated as an approved factor.

## 4. Safety and operational controls

- Keep acquisition read-only and restrict outbound download hosts to CODAL allowlisted domains.
- Enforce response-size, page-count, image-pixel, archive-entry, expanded-size, nesting-depth and processing-time limits.
- Do not execute macros, scripts, embedded files or active content.
- Run complex PDF/OCR/archive parsers in a constrained process with no network access.
- Preserve original bytes and hashes even when parsing fails.
- Make retries idempotent and parser outputs versioned; never overwrite a prior extraction run.
- Do not silently drop unsupported files, unreadable pages, OCR failures or conflicting transcriptions.
- Keep secrets, credentials and personal information out of logs and public CI artifacts.

## 5. Implementation sequence

1. Add regression fixtures for mislabeled PDF/JPEG/PNG/TIFF, HTML error pages, incomplete PDFs, scanned-PDF marker cases and unknown bytes. This tests identification only, not OCR quality.
2. Add a read-only document inventory stage that reports actual type, source metadata, page count and extraction requirement without modifying raw files.
3. Add optional PDF native-text extraction and per-page text-density classification.
4. Add an OCR adapter behind an explicit interface; evaluate Persian financial-document OCR on a manually transcribed, permission-cleared sample set before choosing a default engine.
5. Add image OCR and table extraction with page/cell provenance.
6. Emit the normalized evidence bundle and human-review queue.
7. Add event-claim extraction and reconciliation tests against known Foolad disclosures.
8. Only after independent review, define the approved-ledger contract consumed by the orchestrator and V4.

## 6. Acceptance criteria

- Every downloaded object has immutable bytes, detected type, hash and source metadata.
- Mislabeled extensions/content-types do not cause false classification.
- Scanned PDFs and image-only pages are detected as requiring OCR, not marked as text-extracted.
- Every extracted claim has page-level provenance and parser/OCR version metadata.
- OCR uncertainty and contradictory values remain visible.
- Re-running a parser creates a new extraction version without changing raw evidence or prior review decisions.
- No automated OCR/extraction result can approve an Event Ledger event or production series.
