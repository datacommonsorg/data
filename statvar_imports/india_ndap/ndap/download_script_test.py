# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Hermetic unit tests for download_script.py."""

import io
import json
import os
import tempfile
import unittest
from unittest import mock
import zipfile

from bs4 import BeautifulSoup
import requests

from statvar_imports.india_ndap.ndap import download_script

BASE_URL = ('https://www.rbi.org.in/Scripts/AnnualPublications.aspx?'
            'head=Handbook%20of%20Statistics%20on%20Indian%20States')

VALID_PDF_BYTES = b'%PDF-1.6\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n'


def _make_valid_xlsx_bytes() -> bytes:
    """Builds a minimal valid XLSX ZIP archive in memory."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('[Content_Types].xml', '<Types/>')
        zf.writestr('xl/workbook.xml', '<workbook/>')
    return buf.getvalue()


def _make_index_html(row_html: str) -> str:
    """Wraps a table row in a realistic RBI Handbook HTML envelope."""
    return ('<html><head><title>Reserve Bank of India - Publications</title>'
            '</head><body><h1>Handbook of Statistics on Indian States</h1>'
            f'<table class="tablebg">{row_html}</table></body></html>')


def _make_response(
    status_code: int = 200,
    content: bytes = b'',
) -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.content = content
    resp.text = content.decode('utf-8', errors='replace')
    return resp


class LinkDiscoveryTest(unittest.TestCase):
    """Tests dynamic discovery of RBI Table 7 links."""

    def test_prefers_excel_over_pdf_when_both_exist(self):
        html = _make_index_html(
            '<tr><td>Table 7:&nbsp; State-wise Life Expectancy</td>'
            '<td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/DOCs/7T_HSI.XLSX">XLSX</a></td>'
            '<td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/7T_HSI.PDF">PDF</a></td>'
            '</tr>')
        soup = BeautifulSoup(html, 'html.parser')
        mode, title, url = download_script.find_life_expectancy_link(
            soup, BASE_URL)
        self.assertEqual(mode, 'xlsx')
        self.assertEqual(title, 'Table 7: State-wise Life Expectancy')
        self.assertTrue(url.endswith('7T_HSI.XLSX'))

    def test_discovers_pdf_with_nbsp_and_shifted_table_number(self):
        html = _make_index_html(
            '<tr><td>Table 9:\xa0 State-wise Life Expectancy</td>'
            '<td nowrap>&nbsp;</td>'
            '<td nowrap><a href="https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/9T_HSI2027.PDF">PDF</a></td>'
            '</tr>')
        soup = BeautifulSoup(html, 'html.parser')
        mode, title, url = download_script.find_life_expectancy_link(
            soup, BASE_URL)
        self.assertEqual(mode, 'pdf')
        self.assertEqual(title, 'Table 9: State-wise Life Expectancy')
        self.assertEqual(
            url,
            'https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/9T_HSI2027.PDF',
        )

    def test_falls_back_to_combined_handbook_pdf(self):
        html = _make_index_html(
            '<tr><td>Handbook of Statistics on Indian States 2026-27</td>'
            '<td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/HSIS2027.PDF">PDF</a></td>'
            '</tr>'
            '<tr><td>Table 7: State-wise Life Expectancy</td><td>&nbsp;</td></tr>'
        )
        soup = BeautifulSoup(html, 'html.parser')
        mode, _, url = download_script.find_life_expectancy_link(soup, BASE_URL)
        self.assertEqual(mode, 'handbook_pdf')
        self.assertTrue(url.endswith('HSIS2027.PDF'))

    def test_raises_when_no_matching_link_found(self):
        html = _make_index_html('<tr><td>Table 1: Total Population</td></tr>')
        soup = BeautifulSoup(html, 'html.parser')
        with self.assertRaisesRegex(RuntimeError, 'Could not locate'):
            download_script.find_life_expectancy_link(soup, BASE_URL)


class ValidationAndFetchTest(unittest.TestCase):
    """Tests HTTP retries, soft-404 checks, binary validation, and fallbacks."""

    def test_validate_pdf_bytes_accepts_valid_and_rejects_bad(self):
        download_script._validate_pdf_bytes(VALID_PDF_BYTES, 'https://x/a.pdf')
        with self.assertRaisesRegex(RuntimeError, 'Invalid PDF'):
            download_script._validate_pdf_bytes(b'<html>WAF challenge</html>',
                                                'https://x/a.pdf')
        with self.assertRaisesRegex(RuntimeError, 'Truncated PDF'):
            download_script._validate_pdf_bytes(b'%PDF-1.6\ntruncated',
                                                'https://x/a.pdf')

    def test_validate_excel_bytes_accepts_valid_and_rejects_bad(self):
        download_script._validate_excel_bytes(_make_valid_xlsx_bytes(),
                                              'https://x/a.xlsx')
        with self.assertRaises(download_script.UnsupportedExcelFormatError):
            download_script._validate_excel_bytes(
                download_script.XLS_OLE_SIGNATURE + b'legacy',
                'https://x/a.xls',
            )
        with self.assertRaisesRegex(RuntimeError, 'Invalid Excel'):
            download_script._validate_excel_bytes(b'<html>error</html>',
                                                  'https://x/a.xlsx')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('unrelated.txt', 'hello')
        with self.assertRaisesRegex(RuntimeError, 'missing required XLSX'):
            download_script._validate_excel_bytes(buf.getvalue(),
                                                  'https://x/a.xlsx')

    def test_check_not_soft_404_rejects_unexpected_html(self):
        short_resp = _make_response(200, b'<html>Not Found</html>')
        with self.assertRaisesRegex(RuntimeError, 'short HTML'):
            download_script._check_not_soft_404(short_resp, BASE_URL)

        waf_resp = _make_response(200, b'<html>' + b'x' * 300 + b'</html>')
        with self.assertRaisesRegex(RuntimeError, 'Soft-404'):
            download_script._check_not_soft_404(waf_resp, BASE_URL)

    @mock.patch.object(download_script.time, 'sleep', return_value=None)
    def test_fetch_url_retries_transient_and_fails_fast_on_404(
            self, mock_sleep):
        session = mock.MagicMock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(503, b'unavailable'),
            requests.Timeout('timed out'),
            _make_response(200, b'ok'),
        ]
        resp = download_script.fetch_url(session,
                                         'https://x/test',
                                         retries=3,
                                         backoff_secs=0.5)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(session.get.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

        session_404 = mock.MagicMock(spec=requests.Session)
        session_404.get.return_value = _make_response(404, b'missing')
        with self.assertRaises(download_script.PermanentHttpError):
            download_script.fetch_url(session_404, 'https://x/404', retries=3)
        self.assertEqual(session_404.get.call_count, 1)

    @mock.patch.object(download_script, '_fetch_via_selenium')
    @mock.patch.object(download_script, '_fetch_via_curl_cffi')
    def test_binary_fallbacks_recover_from_waf_and_skip_on_404(
            self, mock_cffi, mock_selenium):
        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(200, b'<html>WAF</html>')
        mock_cffi.return_value = VALID_PDF_BYTES

        result = download_script.fetch_binary_with_fallbacks(
            session,
            'https://rbidocs.rbi.org.in/test.pdf',
            validator=download_script._validate_pdf_bytes,
            referer=BASE_URL,
        )
        self.assertEqual(result, VALID_PDF_BYTES)
        mock_cffi.assert_called_once()
        mock_selenium.assert_not_called()

        # Permanent 404 must not invoke curl_cffi or Selenium.
        mock_cffi.reset_mock()
        session.get.return_value = _make_response(404, b'not found')
        with self.assertRaises(download_script.PermanentHttpError):
            download_script.fetch_binary_with_fallbacks(
                session,
                'https://rbidocs.rbi.org.in/missing.pdf',
                validator=download_script._validate_pdf_bytes,
                referer=BASE_URL,
            )
        mock_cffi.assert_not_called()
        mock_selenium.assert_not_called()


class EndToEndDownloadTest(unittest.TestCase):
    """Tests download_life_expectancy_source file publishing and cleanup."""

    def test_saves_raw_html_and_pdf_and_removes_stale_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = os.path.join(tmpdir, 'config.json')
            source_dir = os.path.join(tmpdir, 'source_files')
            os.makedirs(source_dir)
            stale_pdf = os.path.join(source_dir, 'old_table.pdf')
            stale_xlsx = os.path.join(source_dir, 'old_table.xlsx')
            with open(stale_pdf, 'wb') as f:
                f.write(b'old')
            with open(stale_xlsx, 'wb') as f:
                f.write(b'old')

            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump({
                    'base_url': BASE_URL,
                    'source_dir': source_dir,
                }, f)

            pdf_url = 'https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/7T_HSI30112026.PDF'
            index_html = _make_index_html(
                '<tr><td>Table 7:&nbsp; State-wise Life Expectancy</td>'
                f'<td><a href="{pdf_url}">PDF</a></td></tr>').encode('utf-8')

            session = mock.MagicMock(spec=requests.Session)
            session.get.side_effect = [
                _make_response(200, index_html),
                _make_response(200, VALID_PDF_BYTES),
            ]

            saved_path = download_script.download_life_expectancy_source(
                config_path=config_path,
                session=session,
            )

            self.assertEqual(os.path.basename(saved_path), '7T_HSI30112026.pdf')
            self.assertTrue(os.path.isfile(saved_path))
            self.assertTrue(
                os.path.isfile(os.path.join(source_dir, 'raw_html.html')))
            self.assertFalse(os.path.exists(stale_pdf))
            self.assertFalse(os.path.exists(stale_xlsx))
            with open(saved_path, 'rb') as f:
                self.assertEqual(f.read(), VALID_PDF_BYTES)


if __name__ == '__main__':
    unittest.main()
