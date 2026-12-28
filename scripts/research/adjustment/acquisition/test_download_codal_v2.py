import importlib.util
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name('download_codal_corporate_actions.py')
spec = importlib.util.spec_from_file_location('codal_v2', SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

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
        cases = [(b'\xff\xd8\xffx', 'jpeg'), (b'\x89PNG\r\n\x1a\nx', 'png'), (b'GIF89ax', 'gif'), (b'II*\x00x', 'tiff')]
        for body, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(mod.detect_payload(body)['detected_type'], expected)
                self.assertEqual(mod.detect_payload(body)['validation_status'], 'SIGNATURE_VALID')

    def test_unknown_rejected(self):
        self.assertEqual(mod.detect_payload(b'not a document')['validation_status'], 'UNRECOGNIZED')

if __name__ == '__main__':
    unittest.main(verbosity=2)
