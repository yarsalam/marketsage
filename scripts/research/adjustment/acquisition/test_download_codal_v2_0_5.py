#!/usr/bin/env python3
"""Focused tests for Codal Downloader v2.0.5 resume/manifest behavior."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SOURCE = Path(__file__).with_name("download_codal_corporate_actions.py")
if not SOURCE.exists():
    SOURCE = Path("scripts/research/adjustment/acquisition/download_codal_corporate_actions.py")
if not SOURCE.exists():
    raise RuntimeError(f"Cannot find downloader source: {SOURCE}")

spec = importlib.util.spec_from_file_location("codal_downloader_v205_tested", SOURCE)
if spec is None or spec.loader is None:
    raise RuntimeError(f"Cannot load downloader source: {SOURCE}")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PayloadDetectionTests(unittest.TestCase):
    def test_detects_pdf_by_signature_even_when_content_type_and_extension_are_wrong(self):
        result = mod.detect_payload(b"%PDF-1.7\nbody\n%%EOF", "image/jpeg")
        self.assertEqual(result["detected_type"], "pdf")
        self.assertEqual(result["validation_status"], "PDF_SIGNATURE_AND_EOF")

    def test_detects_jpeg_by_signature_without_relying_on_extension(self):
        result = mod.detect_payload(b"\xff\xd8\xff\xe0payload", "application/octet-stream")
        self.assertEqual(result["detected_type"], "jpeg")
        self.assertEqual(result["validation_status"], "SIGNATURE_VALID")

    def test_detects_png_by_signature(self):
        result = mod.detect_payload(b"\x89PNG\r\n\x1a\npayload", "application/pdf")
        self.assertEqual(result["detected_type"], "png")
        self.assertEqual(result["validation_status"], "SIGNATURE_VALID")

    def test_detects_tiff_by_signature(self):
        result = mod.detect_payload(b"II*\x00payload", "")
        self.assertEqual(result["detected_type"], "tiff")
        self.assertEqual(result["validation_status"], "SIGNATURE_VALID")

    def test_scanned_pdf_is_still_identified_as_pdf_not_mistaken_for_text(self):
        # A PDF signature/EOF proves the container, not that it has a text layer.
        result = mod.detect_payload(b"%PDF-1.4\n/image-only-pages\n%%EOF", "application/octet-stream")
        self.assertEqual(result["detected_type"], "pdf")
        self.assertEqual(result["validation_status"], "PDF_SIGNATURE_AND_EOF")
        self.assertNotIn("ocr_status", result)


class ResumeTests(unittest.TestCase):
    def _valid_record(self, folder: Path, *, kind="attachment", url="https://www.codal.ir/file?id=x"):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "document.pdf"
        path.write_bytes(b"%PDF-1.4\nminimal\n%%EOF")
        return {
            "kind": kind,
            "url": url,
            "status": "DOWNLOADED",
            "path": str(path),
            "sha256": digest(path),
            "bytes": path.stat().st_size,
            "validation": {
                "detected_type": "pdf",
                "validation_status": "PDF_SIGNATURE_AND_EOF",
                "raw_path": str(path),
                "raw_sha256": digest(path),
                "stored_path": str(path),
                "stored_filename": path.name,
            },
        }

    def test_verified_previous_record_is_reusable(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = self._valid_record(Path(tmp))
            self.assertTrue(mod.manifest_record_is_reusable(record))
            reused = mod.find_reusable_manifest_record([record], record["url"], "attachment")
            self.assertIsNotNone(reused)
            self.assertTrue(reused["_resume_reused"])

    def test_corrupt_or_missing_previous_file_is_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = self._valid_record(Path(tmp))
            Path(record["path"]).write_bytes(b"changed")
            self.assertFalse(mod.manifest_record_is_reusable(record))
            self.assertIsNone(mod.find_reusable_manifest_record([record], record["url"], "attachment"))

    def test_failed_previous_record_is_not_reused(self):
        record = {
            "kind": "attachment", "url": "https://www.codal.ir/file?id=x",
            "status": "REJECTED_OR_FAILED", "error": "Connection reset",
        }
        self.assertIsNone(mod.find_reusable_manifest_record([record], record["url"], "attachment"))

    @mock.patch.object(mod, "write_download")
    def test_download_letter_skips_verified_existing_pdf(self, write_mock):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            record = self._valid_record(folder, kind="pdf", url="https://www.codal.ir/DownloadFile.aspx?hs=x")
            results = mod.download_letter(
                {"PdfUrl": "https://www.codal.ir/DownloadFile.aspx?hs=x"},
                folder / "letter", timeout=3, download_html=False,
                download_delay=0, existing_records=[record],
            )
            write_mock.assert_not_called()
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0]["_resume_reused"])

    def test_manifest_merge_preserves_verified_success_over_new_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = self._valid_record(Path(tmp))
            failed = {
                "kind": old["kind"], "url": old["url"],
                "status": "REJECTED_OR_FAILED", "error": "Connection reset",
                "validation": {"validation_status": "TRANSFER_ERROR", "request_attempts": 3},
            }
            merged = mod.merge_manifest_file_records([old], [failed])
            self.assertEqual(len(merged), 1)
            self.assertEqual(merged[0]["status"], "DOWNLOADED")
            self.assertEqual(merged[0]["sha256"], old["sha256"])

    def test_manifest_merge_replaces_old_failure_with_new_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = self._valid_record(Path(tmp))
            failed = {"kind": "attachment", "url": good["url"], "status": "REJECTED_OR_FAILED"}
            merged = mod.merge_manifest_file_records([failed], [good])
            self.assertEqual(len(merged), 1)
            self.assertEqual(merged[0]["status"], "DOWNLOADED")

    def test_resume_reused_records_do_not_replace_or_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = self._valid_record(Path(tmp))
            reused = dict(old, _resume_reused=True)
            merged = mod.merge_manifest_file_records([old], [reused])
            self.assertEqual(len(merged), 1)
            self.assertNotIn("_resume_reused", merged[0])

    def test_orphaned_attachment_is_recovered_as_unmapped(self):
        with tempfile.TemporaryDirectory() as tmp:
            letter = Path(tmp) / "letter"
            attachment_dir = letter / "attachments"
            attachment_dir.mkdir(parents=True)
            file_path = attachment_dir / "old.pdf"
            file_path.write_bytes(b"%PDF-1.4\nminimal\n%%EOF")
            failed = {"kind": "attachment", "url": "https://www.codal.ir/file?id=old",
                      "status": "REJECTED_OR_FAILED"}
            recovered = mod.recover_unmapped_attachment_files(letter, [failed])
            self.assertEqual(len(recovered), 1)
            self.assertEqual(recovered[0]["status"], "RECOVERED_UNMAPPED")
            self.assertEqual(recovered[0]["sha256"], digest(file_path))
            self.assertIsNone(recovered[0].get("url"))

    def test_referenced_attachment_is_not_marked_orphaned(self):
        with tempfile.TemporaryDirectory() as tmp:
            letter = Path(tmp) / "letter"
            attachment_dir = letter / "attachments"
            attachment_dir.mkdir(parents=True)
            file_path = attachment_dir / "old.pdf"
            file_path.write_bytes(b"%PDF-1.4\nminimal\n%%EOF")
            record = {
                "kind": "attachment", "url": "https://www.codal.ir/file?id=old",
                "status": "DOWNLOADED", "path": str(file_path), "sha256": digest(file_path),
            }
            recovered = mod.recover_unmapped_attachment_files(letter, [record])
            self.assertEqual(recovered, [])



class QuerySelectionTests(unittest.TestCase):
    def test_selects_only_requested_capital_increase_category(self):
        args = type("Args", (), {
            "scope": "corporate-actions",
            "query_ids": "category-7-capital-increase",
        })()
        selected = mod.select_query_plan(args)
        self.assertEqual(
            selected,
            [{"id": "category-7-capital-increase", "Category": "7"}],
        )

    def test_query_selection_is_deterministic_and_deduplicated(self):
        args = type("Args", (), {
            "scope": "corporate-actions",
            "query_ids": "category-1-dividend-schedule,category-7-capital-increase,category-1-dividend-schedule",
        })()
        self.assertEqual(
            [item["id"] for item in mod.select_query_plan(args)],
            ["category-7-capital-increase", "category-1-dividend-schedule"],
        )

    def test_unknown_query_id_is_rejected(self):
        args = type("Args", (), {
            "scope": "corporate-actions",
            "query_ids": "category-99-unknown",
        })()
        with self.assertRaisesRegex(ValueError, "Unknown --query-ids"):
            mod.select_query_plan(args)

    def test_query_ids_cannot_be_combined_with_all_scope(self):
        args = type("Args", (), {
            "scope": "all",
            "query_ids": "category-7-capital-increase",
        })()
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            mod.select_query_plan(args)

    def test_explicit_query_filter_excludes_old_category_six_letters(self):
        category_seven = {"_marketSage": {"query_hits": ["category-7-capital-increase"]}}
        category_six = {"_marketSage": {"query_hits": ["category-6-meetings"]}}
        selected = {"category-7-capital-increase"}
        self.assertTrue(mod.letter_matches_query_filter(category_seven, selected))
        self.assertFalse(mod.letter_matches_query_filter(category_six, selected))

    def test_default_filter_keeps_existing_all_discovered_behavior(self):
        old_letter = {"_marketSage": {"query_hits": ["category-6-meetings"]}}
        self.assertTrue(mod.letter_matches_query_filter(old_letter, None))


    def test_verified_resume_reuses_do_not_consume_new_download_limit(self):
        # The limit counter advances only when a letter has at least one new attempt.
        self.assertFalse(mod.download_limit_reached(5, 0))
        self.assertFalse(mod.download_limit_reached(5, 4))
        self.assertTrue(mod.download_limit_reached(5, 5))

    def test_zero_download_limit_remains_unbounded(self):
        self.assertFalse(mod.download_limit_reached(0, 1000))


if __name__ == "__main__":
    unittest.main(verbosity=2)
