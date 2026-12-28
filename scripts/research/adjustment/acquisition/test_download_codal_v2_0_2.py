#!/usr/bin/env python3
"""Offline tests for Codal downloader v2.0.2; no network calls."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("download_codal_corporate_actions.py")
spec = importlib.util.spec_from_file_location("codal_v202", SCRIPT)
if spec is None or spec.loader is None:
    raise RuntimeError(f"Cannot load downloader source: {SCRIPT}")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
if not hasattr(mod, "detect_payload") or not hasattr(mod, "extract_candidate_file_urls"):
    raise RuntimeError(f"Wrong/stale downloader file loaded: {SCRIPT.resolve()}")


class PayloadTests(unittest.TestCase):
    def test_captcha_html_rejected(self):
        body = '<html><title>تأیید کاربر</title>کد امنیتی</html>'.encode()
        self.assertEqual(mod.detect_payload(body, 'text/html')['validation_status'], 'REJECTED_CHALLENGE_OR_ERROR')

    def test_thread_abort_html_rejected(self):
        body = b'<html><title>Thread was being aborted.</title></html>'
        self.assertEqual(mod.detect_payload(body, 'text/html')['validation_status'], 'REJECTED_CHALLENGE_OR_ERROR')

    def test_real_html_accepted(self):
        body = b'<!doctype html><html><body>report</body></html>'
        self.assertEqual(mod.detect_payload(body, 'text/html')['validation_status'], 'VALID_HTML')

    def test_pdf_valid(self):
        body = b'%PDF-1.4\nbody\n%%EOF\n'
        self.assertEqual(mod.detect_payload(body, 'application/pdf')['validation_status'], 'PDF_SIGNATURE_AND_EOF')

    def test_pdf_with_error_suffix_is_candidate(self):
        body = b'%PDF-1.4\nbody\n%%EOF\n<html><title>Thread was being aborted.</title>'
        v = mod.detect_payload(body, 'application/pdf')
        self.assertEqual(v['validation_status'], 'PDF_WITH_TRAILING_HTML_ERROR')
        self.assertLess(v['pdf_eof_end'], len(body))

    def test_image_signatures(self):
        cases = [(b'\xff\xd8\xffx', 'jpeg'), (b'\x89PNG\r\n\x1a\nx', 'png'),
                 (b'GIF89ax', 'gif'), (b'II*\x00x', 'tiff'), (b'MM\x00*x', 'tiff')]
        for body, expected in cases:
            with self.subTest(expected=expected):
                v = mod.detect_payload(body)
                self.assertEqual(v['detected_type'], expected)
                self.assertEqual(v['validation_status'], 'SIGNATURE_VALID')

    def test_unknown_rejected(self):
        self.assertEqual(mod.detect_payload(b'not a document')['validation_status'], 'UNRECOGNIZED')

    def test_raw_candidate_preserved_and_derived_separately(self):
        body = b'%PDF-1.4\nminimal\n%%EOF\n<html><title>Thread was being aborted.</title>'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original_get = mod.http_get
            try:
                mod.http_get = lambda *a, **k: (body, {'content-type': 'application/pdf'}, 200)
                target, error, _headers, validation = mod.write_download(
                    'https://www.codal.ir/DownloadFile.aspx?id=1', root, 'main.pdf', 5
                )
            finally:
                mod.http_get = original_get
            self.assertIsNone(error)
            self.assertIsNotNone(target)
            self.assertEqual(validation['validation_status'], 'PDF_CANDIDATE_TRAILING_SERVER_ERROR')
            raw = Path(validation['raw_path'])
            self.assertEqual(raw.read_bytes(), body)
            self.assertEqual(target.read_bytes(), body[:validation['pdf_eof_end']])
            self.assertNotEqual(raw, target)

    def test_immutable_writer_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = mod.write_immutable_bytes(root / 'evidence.bin', b'first')
            second = mod.write_immutable_bytes(root / 'evidence.bin', b'second')
            self.assertEqual(first.read_bytes(), b'first')
            self.assertEqual(second.read_bytes(), b'second')
            self.assertNotEqual(first, second)

    def test_attachment_aspx_classified_as_attachment_index(self):
        self.assertTrue(mod.is_attachment_index_url('/Reports/Attachment.aspx?LetterSerial=abc'))
        self.assertFalse(mod.is_attachment_index_url('/Reports/Decision.aspx?LetterSerial=abc'))

    def test_inline_js_download_url_extracted(self):
        body = '''<html><body><button onclick="window.open('/DownloadFile.aspx?hs=abc&amp;ft=1005')">download</button></body></html>'''
        urls = mod.extract_candidate_file_urls(body)
        self.assertIn('/DownloadFile.aspx?hs=abc&ft=1005', urls)
        self.assertEqual(len(urls), 1)

    def test_attachment_url_duplicate_downloaded_once_with_correct_kind(self):
        html_body = b'''<!doctype html><html><body><button onclick="window.open('/DownloadFile.aspx?hs=abc&amp;ft=1005')">download</button></body></html>'''
        pdf_body = b'%PDF-1.4\nminimal\n%%EOF\n'
        calls = []
        original_get = mod.http_get

        def fake_get(url, *, timeout, max_bytes=mod.MAX_FILE_BYTES):
            calls.append(url)
            if 'Attachment.aspx' in url:
                return html_body, {'content-type': 'text/html'}, 200
            if 'DownloadFile.aspx' in url:
                return pdf_body, {'content-type': 'application/pdf'}, 200
            raise AssertionError(f'Unexpected URL: {url}')

        letter = {
            'TracingNo': 'L1',
            'Title': 'test',
            'Url': '/Reports/Attachment.aspx?LetterSerial=abc',
            'AttachmentUrl': '/Reports/Attachment.aspx?LetterSerial=abc',
            'PdfUrl': '',
        }
        with tempfile.TemporaryDirectory() as tmp:
            try:
                mod.http_get = fake_get
                results = mod.download_letter(letter, Path(tmp), 5, download_html=True)
            finally:
                mod.http_get = original_get

        index_items = [x for x in results if x.get('kind') == 'attachment_index']
        file_items = [x for x in results if x.get('kind') == 'attachment']
        self.assertEqual(len(index_items), 1)
        self.assertEqual(index_items[0]['status'], 'DOWNLOADED')
        self.assertEqual(len(file_items), 1)
        self.assertEqual(file_items[0]['status'], 'DOWNLOADED')
        self.assertEqual(sum('Attachment.aspx' in x for x in calls), 1)
        self.assertEqual(sum('DownloadFile.aspx' in x for x in calls), 1)


if __name__ == '__main__':
    print(f'Testing source: {SCRIPT.resolve()} | version={mod.VERSION}')
    unittest.main(verbosity=2)
