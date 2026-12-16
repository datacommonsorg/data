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

import csv
import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock
import zipfile

from bs4 import BeautifulSoup
import openpyxl
import requests

from statvar_imports.india_ndap.ndap import download_script

BASE_URL = ('https://www.rbi.org.in/Scripts/AnnualPublications.aspx?'
            'head=Handbook%20of%20Statistics%20on%20Indian%20States')
TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             'test_data')

VALID_PDF_BYTES = b'%PDF-1.6\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n'

SAMPLE_PAGE_1 = """
                       TABLE 7: STATE-WISE LIFE EXPECTANCY
                                                                     (Years)
                           1993-97                1996-2000
State/Union Territory   Male Female Total     Male Female Total
                         2     3      4        11    12    13
Andhra Pradesh         61.2  63.5   62.4      61.1  64.4  62.7
Chhattisgarh             -     -      -         -     -     -
ALL INDIA              60.4  61.8   61.1      61.2  62.7  61.9
                                                                 (Continued)
                                       17
"""

SAMPLE_PAGE_2 = """
                  TABLE 7: STATE-WISE LIFE EXPECTANCY (Concld.)
                                                                     (Years)
                           2019-23                2020-24
State/Union Territory   Male Female Total     Male Female Total
                         80    81    82        84    85    83
Andhra Pradesh         68.5  73.3   70.7      68.8  73.8  71.1
Jammu &
Kashmir                73.4  75.5   74.4      73.8  75.4  74.6
ALL INDIA              68.5  72.5   70.3      68.7  72.8  70.6
-: Not Available.
Notes: 1. Data relating to Bihar...
Source: Sample Registration System (SRS) Abridged Life Tables.
                                       23
"""

SAMPLE_TOC_PAGE = """
                  HANDBOOK OF STATISTICS ON INDIAN STATES 2025-26
                                  CONTENTS
7   State-wise Life Expectancy                                       17
"""


def _make_valid_xlsx_bytes() -> bytes:
    """Builds a minimal valid RBI Table 7 XLSX workbook in memory."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'T_7(i)'
    ws.append(['TABLE 7: STATE-WISE LIFE EXPECTANCY'])
    ws.append([None, '1996-2000', None, None, '2020-24', None, None])
    ws.append([
        'State/Union Territory', 'Male', 'Female', 'Total', 'Male', 'Female',
        'Total'
    ])
    ws.append([None, 11, 12, 13, 84, 85, 83])
    ws.append(['Andhra Pradesh', 61.1, 64.4, 62.7, 68.8, 73.8, 71.1])
    ws.append(['Telangana', '-', '-', '-', 68.6, 73.7, 71.0])
    ws.append(['ALL INDIA', 61.2, 62.7, 61.9, 68.7, 72.8, 70.6])
    ws.append(['Source: ORGI SRS'])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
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

    def test_skips_legacy_xls_and_falls_back_to_pdf_or_handbook(self):
        row_with_xls_and_pdf = _make_index_html(
            '<tr><td>Table 7:&nbsp; State-wise Life Expectancy</td>'
            '<td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/DOCs/7T_HSI.XLS">XLS</a></td>'
            '<td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/7T_HSI.PDF">PDF</a></td>'
            '</tr>')
        mode, _, url = download_script.find_life_expectancy_link(
            BeautifulSoup(row_with_xls_and_pdf, 'html.parser'), BASE_URL)
        self.assertEqual(mode, 'pdf')
        self.assertTrue(url.endswith('7T_HSI.PDF'))

        row_with_xls_only = _make_index_html(
            '<tr><td>Handbook of Statistics on Indian States 2026-27</td>'
            '<td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/HSIS2027.PDF">PDF</a></td>'
            '</tr>'
            '<tr><td>Table 7: State-wise Life Expectancy</td>'
            '<td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/DOCs/7T_HSI.XLS">XLS</a></td>'
            '</tr>')
        mode, _, url = download_script.find_life_expectancy_link(
            BeautifulSoup(row_with_xls_only, 'html.parser'), BASE_URL)
        self.assertEqual(mode, 'handbook_pdf')
        self.assertTrue(url.endswith('HSIS2027.PDF'))

    def test_discovers_links_from_real_rbi_index_html_fixture(self):
        fixture_path = os.path.join(TEST_DATA_DIR,
                                    'rbi_handbook_index_sample.html')
        with open(fixture_path, 'rb') as fixture_file:
            raw_html = fixture_file.read()
        download_script._check_not_soft_404(_make_response(200, raw_html),
                                            BASE_URL)
        soup = BeautifulSoup(raw_html, 'html.parser')
        mode, title, url = download_script.find_life_expectancy_link(
            soup, BASE_URL)
        self.assertEqual(mode, 'pdf')
        self.assertEqual(title, 'Table 7: State-wise Life Expectancy')
        self.assertEqual(
            url,
            'https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/'
            '7T_HSI3011202667FF2AA86D8645D5BAD19C83BF7ED659.PDF',
        )
        handbook_url = download_script.find_handbook_pdf_url(soup, BASE_URL)
        self.assertEqual(
            handbook_url,
            'https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/'
            '0HSIS30112026_FL51CD1464EA2843638B1C96BC30BE2889.PDF',
        )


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
    def test_binary_fallbacks_recover_from_waf_and_skip_on_404_or_bug(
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

        # Programming errors inside validator must fail fast without fallback.
        session.get.return_value = _make_response(200, VALID_PDF_BYTES)
        with self.assertRaises(TypeError):
            download_script.fetch_binary_with_fallbacks(
                session,
                'https://rbidocs.rbi.org.in/bug.pdf',
                validator=mock.MagicMock(side_effect=TypeError('bad arg')),
                referer=BASE_URL,
            )
        mock_cffi.assert_not_called()
        mock_selenium.assert_not_called()

    @mock.patch.object(download_script.time, 'sleep', return_value=None)
    @mock.patch.object(download_script,
                       '_fetch_via_curl_cffi',
                       side_effect=ImportError('No module named curl_cffi'))
    def test_selenium_fallback_ignores_missing_curl_cffi_and_completes(
            self, mock_cffi, unused_mock_sleep):

        class FakeWebDriverException(Exception):
            pass

        download_dir_holder: dict[str, str] = {}

        class FakeChromeOptions:

            def add_argument(self, unused_arg):
                pass

            def add_experimental_option(self, name, value):
                if name == 'prefs':
                    download_dir_holder['dir'] = value[
                        'download.default_directory']

        driver = mock.MagicMock()
        driver.get_cookies.return_value = [{'name': 'sid', 'value': 'abc'}]
        driver.execute_script.return_value = 'FakeChrome/131'

        poll_count = {'n': 0}

        def fake_monotonic():
            poll_count['n'] += 1
            if poll_count['n'] == 1:
                return 0.0
            if poll_count['n'] in (2, 3):
                return 12.0
            with open(os.path.join(download_dir_holder['dir'], 'table7.pdf'),
                      'wb') as pdf_file:
                pdf_file.write(VALID_PDF_BYTES)
            return 14.0

        fake_webdriver = types.SimpleNamespace(
            ChromeOptions=FakeChromeOptions,
            ChromeService=mock.MagicMock(),
            Chrome=mock.MagicMock(return_value=driver),
        )
        fake_exceptions = types.SimpleNamespace(
            WebDriverException=FakeWebDriverException)
        fake_common = types.SimpleNamespace(exceptions=fake_exceptions)
        fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver,
                                              common=fake_common)

        with (
                mock.patch.dict(
                    sys.modules,
                    {
                        'selenium': fake_selenium,
                        'selenium.webdriver': fake_webdriver,
                        'selenium.common': fake_common,
                        'selenium.common.exceptions': fake_exceptions,
                    },
                ),
                mock.patch.object(download_script.time,
                                  'monotonic',
                                  side_effect=fake_monotonic),
        ):
            result = download_script._fetch_via_selenium(
                'https://rbidocs.rbi.org.in/table7.pdf',
                referer=BASE_URL,
                validator=download_script._validate_pdf_bytes,
                timeout_secs=30,
            )

        self.assertEqual(result, VALID_PDF_BYTES)
        mock_cffi.assert_called_once()
        driver.quit.assert_called_once()

    @mock.patch.object(download_script,
                       '_fetch_via_curl_cffi',
                       side_effect=RuntimeError('cffi blocked'))
    def test_binary_fallbacks_aggregates_selenium_webdriver_exception(
            self, unused_mock_cffi):

        class FakeWebDriverException(Exception):
            pass

        class FakeChromeOptions:

            def add_argument(self, unused_arg):
                pass

            def add_experimental_option(self, unused_name, unused_value):
                pass

        fake_webdriver = types.SimpleNamespace(
            ChromeOptions=FakeChromeOptions,
            ChromeService=mock.MagicMock(),
            Chrome=mock.MagicMock(
                side_effect=FakeWebDriverException('chromedriver crashed')),
        )
        fake_exceptions = types.SimpleNamespace(
            WebDriverException=FakeWebDriverException)
        fake_common = types.SimpleNamespace(exceptions=fake_exceptions)
        fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver,
                                              common=fake_common)

        session = mock.MagicMock(spec=requests.Session)
        session.get.return_value = _make_response(200, b'<html>WAF</html>')

        with mock.patch.dict(
                sys.modules,
            {
                'selenium': fake_selenium,
                'selenium.webdriver': fake_webdriver,
                'selenium.common': fake_common,
                'selenium.common.exceptions': fake_exceptions,
            },
        ):
            with self.assertRaisesRegex(
                    RuntimeError,
                    r'All download methods failed.*requests:.*curl_cffi:.*selenium:',
            ):
                download_script.fetch_binary_with_fallbacks(
                    session,
                    'https://rbidocs.rbi.org.in/test.pdf',
                    validator=download_script._validate_pdf_bytes,
                    referer=BASE_URL,
                )


class TableExtractionTest(unittest.TestCase):
    """Tests RBI PDF and Excel table extraction and validation guards."""

    def test_is_valid_srs_period(self):
        for good in ('1993-97', '1996-00', '1996-2000', '2020-24', '2020-2024',
                     '2020\u201324'):
            self.assertTrue(download_script.is_valid_srs_period(good), good)
        for bad in ('2025-26', '2020-22', '1993-99', '2024', 'abc-de'):
            self.assertFalse(download_script.is_valid_srs_period(bad), bad)

    def test_parses_multipage_pdf_and_skips_toc_and_wrapped_state(self):
        records = download_script.parse_pdf_page_texts(
            [SAMPLE_TOC_PAGE, SAMPLE_PAGE_1, SAMPLE_PAGE_2])
        by_key = {
            (r['State/UT'], r['Time period'], r['Gender']):
                r['Life expectancy in years'] for r in records
        }
        self.assertEqual(by_key[('Andhra Pradesh', '1993-97', 'Male')], '61.2')
        self.assertEqual(by_key[('Andhra Pradesh', '1996-2000', 'Total')],
                         '62.7')
        self.assertEqual(by_key[('Chhattisgarh', '1993-97', 'Female')], '')
        self.assertEqual(by_key[('Jammu & Kashmir', '2020-24', 'Total')],
                         '74.6')
        self.assertEqual(by_key[('ALL INDIA', '2020-24', 'Female')], '72.8')

    def test_respects_dynamic_gender_column_order(self):
        reordered_page = """
                        TABLE 7: STATE-WISE LIFE EXPECTANCY
                                    2020-24
        State/Union Territory   Total  Female  Male
        Kerala                  75.6    78.7   72.5
        """
        records = download_script.parse_pdf_page_texts([reordered_page])
        by_gender = {r['Gender']: r['Life expectancy in years'] for r in records}
        self.assertEqual(by_gender, {
            'Total': '75.6',
            'Female': '78.7',
            'Male': '72.5',
        })

    def test_raises_on_duplicate_or_malformed_or_missing_pdf_rows(self):
        with self.assertRaisesRegex(RuntimeError, 'Duplicate entry'):
            download_script.parse_pdf_page_texts([SAMPLE_PAGE_1, SAMPLE_PAGE_1])

        broken_page = """
                        TABLE 7: STATE-WISE LIFE EXPECTANCY
                                    2020-24
        State/Union Territory   Male  Female  Total
        Kerala                  72.5  78.7
        """
        with self.assertRaisesRegex(RuntimeError, 'Unparseable data row'):
            download_script.parse_pdf_page_texts([broken_page])

        with self.assertRaisesRegex(RuntimeError, 'No State-wise Life'):
            download_script.parse_pdf_page_texts([SAMPLE_TOC_PAGE])

    def test_extract_pdf_page_texts_with_mocked_pypdf_and_import_error(self):
        fake_page = mock.MagicMock()
        fake_page.extract_text.return_value = SAMPLE_PAGE_1
        fake_reader = mock.MagicMock()
        fake_reader.pages = [fake_page]
        fake_pypdf = mock.MagicMock()
        fake_pypdf.PdfReader.return_value = fake_reader

        with mock.patch.dict(sys.modules, {'pypdf': fake_pypdf}):
            pages = download_script.extract_pdf_page_texts('/tmp/fake.pdf')
        self.assertEqual(pages, [SAMPLE_PAGE_1])
        fake_page.extract_text.assert_called_once_with(extraction_mode='layout')

        with mock.patch.dict(sys.modules, {'pypdf': None}):
            with self.assertRaisesRegex(ImportError, 'requirements.txt'):
                download_script.extract_pdf_page_texts('/tmp/fake.pdf')

    def test_parses_real_rbi_table7_page7_fixture(self):
        fixture_path = os.path.join(TEST_DATA_DIR,
                                    'rbi_table7_page7_sample.txt')
        with open(fixture_path, 'r', encoding='utf-8') as fixture_file:
            page_text = fixture_file.read()
        records = download_script.parse_pdf_page_texts([page_text])
        self.assertEqual(len(records), 23 * 4 * 3)
        self.assertEqual(len({r['State/UT'] for r in records}), 23)
        self.assertEqual(
            sorted({r['Time period'] for r in records}),
            ['2017-21', '2018-22', '2019-23', '2020-24'],
        )
        by_key = {
            (r['State/UT'], r['Time period'], r['Gender']):
                r['Life expectancy in years'] for r in records
        }
        self.assertEqual(by_key[('ALL INDIA', '2020-24', 'Total')], '70.6')
        self.assertEqual(by_key[('Kerala', '2020-24', 'Female')], '78.7')
        self.assertEqual(by_key[('Jammu & Kashmir', '2020-24', 'Male')], '73.8')
        self.assertEqual(by_key[('Telangana', '2017-21', 'Total')], '70.1')


class EndToEndDownloadTest(unittest.TestCase):
    """Tests download_life_expectancy_data in both PDF and Excel modes."""

    def test_downloads_pdf_archives_raw_files_and_writes_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = os.path.join(tmpdir, 'source_files')
            input_dir = os.path.join(tmpdir, 'input_files')
            os.makedirs(source_dir)
            stale_pdf = os.path.join(source_dir, 'old_table.pdf')
            with open(stale_pdf, 'wb') as f:
                f.write(b'old')

            config_path = os.path.join(tmpdir, 'config.json')
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_url': BASE_URL,
                        'source_dir': source_dir,
                        'input_dir': input_dir,
                        'output_filename': 'India_LifeExpectancy_input.csv',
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

            with mock.patch.object(
                    download_script,
                    'extract_pdf_page_texts',
                    return_value=[SAMPLE_PAGE_1, SAMPLE_PAGE_2],
            ):
                raw_path, csv_path = (
                    download_script.download_life_expectancy_data(
                        config_path=config_path,
                        session=session,
                    ))

            self.assertEqual(os.path.basename(raw_path), '7T_HSI30112026.pdf')
            self.assertTrue(os.path.isfile(raw_path))
            self.assertTrue(
                os.path.isfile(os.path.join(source_dir, 'raw_html.html')))
            self.assertFalse(os.path.exists(stale_pdf))
            self.assertTrue(os.path.isfile(csv_path))

            with open(csv_path, newline='', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 36)
            by_key = {
                (r['State/UT'], r['Time period'], r['Gender']):
                    r['Life expectancy in years'] for r in rows
            }
            self.assertEqual(by_key[('Jammu & Kashmir', '2020-24', 'Total')],
                             '74.6')
            self.assertEqual(by_key[('ALL INDIA', '1996-2000', 'Male')], '61.2')

    def test_downloads_xlsx_and_writes_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            source_dir = os.path.join(tmpdir, 'source_files')
            input_dir = os.path.join(tmpdir, 'input_files')
            config_path = os.path.join(tmpdir, 'config.json')
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_url': BASE_URL,
                        'source_dir': source_dir,
                        'input_dir': input_dir,
                        'output_filename': 'India_LifeExpectancy_input.csv',
                    }, f)

            xlsx_url = 'https://rbidocs.rbi.org.in/rdocs/Publications/DOCs/7T_HSI2027.XLSX'
            index_html = _make_index_html(
                '<tr><td>Table 7:&nbsp; State-wise Life Expectancy</td>'
                f'<td><a href="{xlsx_url}">XLSX</a></td></tr>').encode('utf-8')

            session = mock.MagicMock(spec=requests.Session)
            session.get.side_effect = [
                _make_response(200, index_html),
                _make_response(200, _make_valid_xlsx_bytes()),
            ]

            raw_path, csv_path = download_script.download_life_expectancy_data(
                config_path=config_path,
                session=session,
            )

            self.assertEqual(os.path.basename(raw_path), '7T_HSI2027.xlsx')
            with open(csv_path, newline='', encoding='utf-8') as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 18)
            by_key = {
                (r['State/UT'], r['Time period'], r['Gender']):
                    r['Life expectancy in years'] for r in rows
            }
            self.assertEqual(by_key[('Andhra Pradesh', '1996-2000', 'Total')],
                             '62.7')
            self.assertEqual(by_key[('Telangana', '1996-2000', 'Male')], '')
            self.assertEqual(by_key[('Telangana', '2020-24', 'Female')], '73.7')
            self.assertEqual(by_key[('ALL INDIA', '2020-24', 'Total')], '70.6')


if __name__ == '__main__':
    unittest.main()
