# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for rbi_sdp_download.py and rbi_sdp_preprocess.py."""

import io
import itertools
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock
import zipfile
import zlib

from bs4 import BeautifulSoup
import openpyxl
import requests

from statvar_imports.india_rbistatedomesticproduct import rbi_sdp_download
from statvar_imports.india_rbistatedomesticproduct import rbi_sdp_preprocess

SAMPLE_EXCEL_HTML = """
<html>
<head><title>Handbook of Statistics on Indian States - Reserve Bank of India</title></head>
<body>
<table class="tablebg">
  <tr><td class="tableheader"><b>HEALTH</b></td></tr>
  <tr>
    <td><a class="link2" href="PublicationsView.aspx?id=1">Table 18: Some Health Table</a></td>
    <td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/DOCs/18T.XLSX">XLS</a></td>
  </tr>
  <tr><td class="tableheader"><b>STATE DOMESTIC PRODUCT</b></td></tr>
  <tr>
    <td><a class="link2" href="PublicationsView.aspx?id=2">Table 19: Per Capita Net State Domestic Product (Current Prices)</a></td>
    <td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/DOCs/19T.XLSX">XLS</a></td>
  </tr>
  <tr>
    <td><a class="link2" href="PublicationsView.aspx?id=3">Table 20: Per Capita Net State Domestic Product (Constant Prices)</a></td>
    <td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/DOCs/20T.XLSX">XLS</a></td>
  </tr>
  <tr><td class="tableheader"><b>AGRICULTURE AND ALLIED</b></td></tr>
  <tr>
    <td><a class="link2" href="PublicationsView.aspx?id=4">Table 53: Land Use</a></td>
    <td><a href="https://rbidocs.rbi.org.in/rdocs/Publications/DOCs/53T.XLSX">XLS</a></td>
  </tr>
</table>
</body>
</html>
"""

SAMPLE_PDF_ONLY_HTML = """
<html>
<head><title>Handbook of Statistics on Indian States - Reserve Bank of India</title></head>
<body>
<table class="tablebg">
  <tr><td class="tableheader"><b>Nov 30, 2026</b></td></tr>
  <tr>
    <td>Handbook of Statistics on Indian States 2025-26
      <br>(Note: To obtain the tables in time series, please access the
      <a href="https://data.rbi.org.in">Database on Indian Economy</a>)
    </td>
    <td>
      <a href="https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/0HSIS30112026_TEST.PDF">PDF</a>
    </td>
  </tr>
</table>
</body>
</html>
"""


def _make_valid_xlsx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', '<Types/>')
        zf.writestr('xl/workbook.xml', '<workbook/>')
    return buf.getvalue()


def _make_valid_pdf_bytes(body: bytes = b'1.4 fake-pdf') -> bytes:
    return rbi_sdp_download.PDF_SIGNATURE + body + b'\n%%EOF\n'


def _make_response(status_code: int, content: bytes) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response._content = content  # pylint: disable=protected-access
    return response


def _cell(
    text: str,
    left: float = 0.0,
    width: float = 50.0,
    top: float = 0.0,
    height: float = 10.0,
) -> dict:
    return {
        'text': text,
        'left': left,
        'width': width,
        'top': top,
        'height': height,
    }


def _row(*texts: str) -> list[dict]:
    return [_cell(t) for t in texts]


class RbiSdpDownloadTest(unittest.TestCase):

    def test_find_sdp_excel_links_stops_at_next_section(self):
        soup = BeautifulSoup(SAMPLE_EXCEL_HTML, 'html.parser')
        links = rbi_sdp_download.find_sdp_excel_links(
            soup, 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx')
        self.assertEqual(len(links), 2)
        self.assertEqual(links[0][0], 19)
        self.assertEqual(links[1][0], 20)
        self.assertTrue(links[0][2].endswith('19T.XLSX'))

    def test_find_sdp_excel_links_returns_empty_for_pdf_only_page(self):
        soup = BeautifulSoup(SAMPLE_PDF_ONLY_HTML, 'html.parser')
        links = rbi_sdp_download.find_sdp_excel_links(
            soup, 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx')
        self.assertEqual(links, [])

    def test_find_handbook_pdf_url_locates_combined_pdf(self):
        soup = BeautifulSoup(SAMPLE_PDF_ONLY_HTML, 'html.parser')
        pdf_url = rbi_sdp_download.find_handbook_pdf_url(
            soup, 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx')
        self.assertEqual(
            pdf_url,
            'https://rbidocs.rbi.org.in/rdocs/Publications/PDFs/0HSIS30112026_TEST.PDF',
        )

    def test_parse_toc_sdp_tables_discovers_range_and_next_section(self):
        toc_pages = [
            {
                'data': [_row('FOREWORD'),
                         _row('STATE DOMESTIC PRODUCT text')]
            },
            {
                'data': [
                    _row('CONTENTS'),
                    _row('HEALTH'),
                    _row('18 State-wise Health 2011-12 2024-25 60'),
                    _row('STATE DOMESTIC PRODUCT'),
                    _row(
                        '19 Per Capita Net State Domestic Product 2011-12 2025-26 65'
                    ),
                    _row('20 Per Capita Net State Domestic Product'),
                    _row('(Constant Prices) 2011-12 2025-26 67'),
                    _row('AGRICULTURE AND ALLIED'),
                    _row('21 Land Use 2004-05 2024-25 69'),
                ]
            },
        ]
        tables, next_page = rbi_sdp_preprocess.parse_toc_sdp_tables(toc_pages)
        self.assertEqual(tables, [(19, 65), (20, 67)])
        self.assertEqual(next_page, 69)

    def test_parse_pdf_table_page_parses_indian_numbers_and_dashes(self):
        page_data = [
            _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
            _row('(Current Prices)'),
            _row('(₹)'),
            _row('Base: 2011-12'),
            _row('State/Union Territory'),
            _row('2023-24 2024-25 2025-26'),
            _row('Andhra Pradesh 2,39,311 2,66,699 2,94,507'),
            _row('Ladakh 2,42,360 - -'),
            _row('-: Not Available.'),
            _row('Source: NSO.'),
        ]
        parsed = rbi_sdp_preprocess.parse_pdf_table_page(page_data)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed['table_num'], 19)
        self.assertEqual(parsed['years'], ['2023-24', '2024-25', '2025-26'])
        self.assertEqual(parsed['unparsed'], [])
        self.assertEqual(
            parsed['rows'],
            [
                ('Andhra Pradesh', ['2,39,311', '2,66,699', '2,94,507']),
                ('Ladakh', ['2,42,360', '-', '-']),
            ],
        )

    def test_parse_split_body_rows_handles_wrapped_state_names(self):
        split_data = [
            [_cell('TABLE 30:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell(''), _cell('(Constant Prices)')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2011-12 2012-13')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell(''), _cell('26,565 27,265')],
            [_cell('Islands'), _cell('')],
            [_cell('Andhra Pradesh'),
             _cell('52,04,052 52,56,943')],
            [_cell('-: Not Available.'), _cell('')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_data, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar Islands', ['26,565', '27,265']),
                ('Andhra Pradesh', ['52,04,052', '52,56,943']),
            ],
        )

    def test_write_table_xlsx_produces_expected_rbi_sheet_layout(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            entries = [
                (
                    77,
                    {
                        'table_num':
                            19,
                        'title':
                            'TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT',
                        'subtitle':
                            '(Current Prices)',
                        'unit':
                            '(₹)',
                        'base':
                            'Base: 2011-12',
                        'years': ['2023-24', '2024-25'],
                        'rows': [('Bihar', ['62,204', '-'])],
                        'unparsed': [],
                    },
                ),
                (
                    78,
                    {
                        'table_num':
                            19,
                        'title':
                            'TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT',
                        'subtitle':
                            '(Current Prices) (Concld.)',
                        'unit':
                            '(₹)',
                        'base':
                            'Base: 2011-12',
                        'years': ['2025-26'],
                        'rows': [('Bihar', ['76,300'])],
                        'unparsed': [],
                    },
                ),
            ]
            out_path = rbi_sdp_preprocess.write_table_xlsx(19, entries, tmpdir)
            wb = openpyxl.load_workbook(out_path)
            self.assertEqual(wb.sheetnames, ['T_19(i)', 'T_19(ii)'])
            ws1 = wb['T_19(i)']
            self.assertEqual(ws1['B2'].value,
                             'TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT')
            self.assertEqual(ws1['B3'].value, '(Current Prices)')
            self.assertEqual(ws1['B5'].value, 'State/Union Territory')
            self.assertEqual(ws1['C5'].value, 'Base: 2011-12')
            self.assertEqual(ws1['C6'].value, '2023-24')
            self.assertEqual(ws1['B7'].value, 'Bihar')
            self.assertEqual(ws1['C7'].value, 62204)
            self.assertEqual(ws1['D7'].value, '-')

    def test_download_state_tables_primary_excel_mode(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, 'config.json')
            out_dir = os.path.join(tmpdir, 'source_files')
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_url':
                            'https://www.rbi.org.in/Scripts/AnnualPublications.aspx',
                        'download_dir':
                            out_dir,
                    },
                    f,
                )

            fake_xlsx = _make_valid_xlsx_bytes()
            mock_session = mock.MagicMock(spec=requests.Session)
            mock_session.get.side_effect = [
                _make_response(200, SAMPLE_EXCEL_HTML.encode('utf-8')),
                _make_response(200, fake_xlsx),
                _make_response(200, fake_xlsx),
            ]

            published = rbi_sdp_download.download_state_tables(
                config_path=cfg_path,
                output_dir_override=out_dir,
                session=mock_session,
            )
            self.assertEqual(len(published), 2)
            self.assertTrue(
                os.path.exists(os.path.join(out_dir, 'raw_html.html')))

    def test_download_state_tables_falls_back_to_pdf_when_excel_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, 'config.json')
            out_dir = os.path.join(tmpdir, 'source_files')
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_url':
                            'https://www.rbi.org.in/Scripts/AnnualPublications.aspx',
                        'download_dir':
                            out_dir,
                    },
                    f,
                )

            fake_pdf = _make_valid_pdf_bytes(b'1.4 fake-pdf')
            mock_session = mock.MagicMock(spec=requests.Session)
            mock_session.get.side_effect = [
                _make_response(200, SAMPLE_PDF_ONLY_HTML.encode('utf-8')),
                _make_response(200, fake_pdf),
            ]

            toc_json = [{
                'data': [
                    _row('CONTENTS'),
                    _row('STATE DOMESTIC PRODUCT'),
                    _row(
                        '19 Per Capita Net State Domestic Product 2011-12 2025-26 65'
                    ),
                    _row('AGRICULTURE AND ALLIED'),
                    _row('20 Land Use 2011-12 2025-26 67'),
                ]
            }]
            table_page_1 = {
                'data': [
                    _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                    _row('(Current Prices)'),
                    _row('(₹)'),
                    _row('Base: 2011-12'),
                    [_cell('State/Union Territory', left=80.0, width=70.0)],
                    [_cell('2023-24 2024-25', left=190.0, width=100.0)],
                    _row('Andaman & Nicobar'),
                    _row('26,044Islands26,565'),
                    _row('Bihar 62,204 69,211'),
                ]
            }
            table_page_1_split = {
                'data': [
                    [
                        _cell('TABLE 19:'),
                        _cell('PER CAPITA NET STATE DOMESTIC PRODUCT')
                    ],
                    [_cell('State/Union Territory'),
                     _cell('')],
                    [_cell(''), _cell('2023-24 2024-25')],
                    [_cell('Andaman & Nicobar'),
                     _cell('')],
                    [_cell(''), _cell('26,565 26,044')],
                    [_cell('Islands'), _cell('')],
                    [_cell('Bihar'), _cell('62,204 69,211')],
                ]
            }
            table_page_2 = {
                'data': [
                    _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                    _row('(Current Prices) (Concld.)'),
                    _row('(₹)'),
                    _row('Base: 2011-12'),
                    _row('State/Union Territory'),
                    _row('2025-26'),
                    _row('Andaman & Nicobar Islands -'),
                    _row('Bihar 76,300'),
                ]
            }

            fake_tabula = types.SimpleNamespace()

            def _fake_read_pdf(pdf_path, pages, **kwargs):
                del pdf_path
                if pages == '1-20':
                    return toc_json
                if pages == '65-105':
                    # Put TABLE 19 at PDF page 70 (offset = +5).
                    return [{'data': []}] * 5 + [table_page_1]
                if pages == '70-71':
                    return [table_page_1, table_page_2]
                if pages == '70' and kwargs.get('columns'):
                    return [table_page_1_split]
                raise AssertionError(
                    f'Unexpected read_pdf call: {pages} {kwargs}')

            fake_tabula.read_pdf = _fake_read_pdf

            os.makedirs(out_dir, exist_ok=True)
            stale_xlsx = os.path.join(out_dir, 'stale_prior.xlsx')
            with open(stale_xlsx, 'wb') as f:
                f.write(_make_valid_xlsx_bytes())

            downloaded = rbi_sdp_download.download_state_tables(
                config_path=cfg_path,
                output_dir_override=out_dir,
                session=mock_session,
            )
            expected_pdf = os.path.join(out_dir, '0HSIS30112026_TEST.pdf')
            self.assertEqual(downloaded, [expected_pdf])
            self.assertTrue(os.path.exists(expected_pdf))
            self.assertFalse(os.path.exists(stale_xlsx))

            with mock.patch.dict(sys.modules, {'tabula': fake_tabula}):
                published = rbi_sdp_preprocess.preprocess_state_tables(
                    config_path=cfg_path,
                    input_dir_override=out_dir,
                    output_dir_override=out_dir,
                )

            self.assertEqual(len(published), 1)
            self.assertTrue(os.path.exists(expected_pdf))
            wb = openpyxl.load_workbook(published[0])
            self.assertEqual(wb.sheetnames, ['T_19(i)', 'T_19(ii)'])
            self.assertEqual(wb['T_19(i)']['B7'].value,
                             'Andaman & Nicobar Islands')
            self.assertEqual(wb['T_19(i)']['C7'].value, 26565)
            self.assertEqual(wb['T_19(i)']['D7'].value, 26044)
            self.assertEqual(wb['T_19(ii)']['C8'].value, 76300)

    def test_download_raises_when_neither_excel_nor_pdf_present(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, 'config.json')
            out_dir = os.path.join(tmpdir, 'source_files')
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_url':
                            'https://www.rbi.org.in/Scripts/AnnualPublications.aspx',
                        'download_dir':
                            out_dir,
                    },
                    f,
                )

            empty_html = b'<html><head><title>Handbook</title></head><body></body></html>'
            mock_session = mock.MagicMock(spec=requests.Session)
            mock_session.get.return_value = _make_response(200, empty_html)

            with self.assertRaises(RuntimeError):
                rbi_sdp_download.download_state_tables(
                    config_path=cfg_path,
                    output_dir_override=out_dir,
                    session=mock_session,
                )

    def test_fetch_url_retries_transient_503_and_succeeds(self):
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.side_effect = [
            _make_response(503, b'Service Unavailable'),
            _make_response(200, b'ok'),
        ]
        with mock.patch.object(rbi_sdp_download.time, 'sleep'):
            resp = rbi_sdp_download.fetch_url(mock_session,
                                              'https://example.org/test',
                                              retries=3,
                                              backoff_secs=0.01)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_session.get.call_count, 2)

    def test_fetch_url_fails_fast_on_404(self):
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _make_response(404, b'Not Found')
        with self.assertRaises(RuntimeError):
            rbi_sdp_download.fetch_url(mock_session,
                                       'https://example.org/missing',
                                       retries=3,
                                       backoff_secs=0.01)
        self.assertEqual(mock_session.get.call_count, 1)

    def test_fetch_binary_falls_back_to_curl_cffi_on_waf_html(self):
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _make_response(
            200, b'<!DOCTYPE html><html>challenge</html>')
        fake_pdf = _make_valid_pdf_bytes(b'1.5 real-pdf')
        with mock.patch.object(rbi_sdp_download,
                               '_fetch_via_curl_cffi',
                               return_value=fake_pdf) as mock_cffi:
            result = rbi_sdp_download.fetch_binary_with_fallbacks(
                mock_session,
                'https://rbidocs.rbi.org.in/test.pdf',
                validator=rbi_sdp_download._validate_pdf_bytes,  # pylint: disable=protected-access
            )
        self.assertEqual(result, fake_pdf)
        mock_cffi.assert_called_once()

    def test_fetch_binary_falls_back_to_selenium_when_cffi_challenged(self):
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _make_response(
            200, b'<!DOCTYPE html><html>challenge</html>')
        fake_pdf = _make_valid_pdf_bytes(b'1.5 browser-pdf')
        with mock.patch.object(
                rbi_sdp_download,
                '_fetch_via_curl_cffi',
                return_value=b'<!DOCTYPE html><html>challenge2</html>',
        ), mock.patch.object(rbi_sdp_download,
                             '_fetch_via_selenium',
                             return_value=fake_pdf) as mock_sel:
            result = rbi_sdp_download.fetch_binary_with_fallbacks(
                mock_session,
                'https://rbidocs.rbi.org.in/test.pdf',
                validator=rbi_sdp_download._validate_pdf_bytes,  # pylint: disable=protected-access
            )
        self.assertEqual(result, fake_pdf)
        mock_sel.assert_called_once()

    def test_validate_excel_bytes_rejects_legacy_xls(self):
        legacy_xls = rbi_sdp_download.XLS_OLE_SIGNATURE + b'legacy-xls-body'
        with self.assertRaises(ValueError):
            rbi_sdp_download._validate_excel_bytes(  # pylint: disable=protected-access
                legacy_xls, 'https://rbidocs.rbi.org.in/table.xls')

    def test_fetch_binary_fails_fast_on_legacy_xls_value_error(self):
        legacy_xls = rbi_sdp_download.XLS_OLE_SIGNATURE + b'legacy-xls-body'
        mock_session = mock.MagicMock(spec=requests.Session)
        mock_session.get.return_value = _make_response(200, legacy_xls)
        with mock.patch.object(
                rbi_sdp_download,
                '_fetch_via_curl_cffi',
        ) as mock_cffi, mock.patch.object(
                rbi_sdp_download,
                '_fetch_via_selenium',
        ) as mock_sel:
            with self.assertRaises(ValueError):
                rbi_sdp_download.fetch_binary_with_fallbacks(
                    mock_session,
                    'https://rbidocs.rbi.org.in/table.xls',
                    validator=rbi_sdp_download._validate_excel_bytes,  # pylint: disable=protected-access
                )
        mock_cffi.assert_not_called()
        mock_sel.assert_not_called()

    def test_create_retry_session_disables_urllib3_retries(self):
        session = rbi_sdp_download.create_retry_session()
        try:
            for prefix in ('https://', 'http://'):
                adapter = session.get_adapter(prefix + 'www.rbi.org.in/')
                self.assertEqual(adapter.max_retries.total, 0)
        finally:
            session.close()

    def test_fetch_via_selenium_sets_referer_via_cdp_before_get(self):
        fake_pdf = _make_valid_pdf_bytes(b'1.5 selenium-pdf')
        call_order: list[tuple] = []
        mock_driver = mock.MagicMock()

        def _record_cdp(cmd, params):
            call_order.append(('cdp', cmd, params))

        def _record_get(url):
            call_order.append(('get', url))

        mock_driver.execute_cdp_cmd.side_effect = _record_cdp
        mock_driver.get.side_effect = _record_get

        fake_webdriver = types.SimpleNamespace(
            ChromeOptions=mock.MagicMock,
            ChromeService=mock.MagicMock,
            Chrome=mock.MagicMock(return_value=mock_driver),
        )
        fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver)
        target_url = 'https://rbidocs.rbi.org.in/test.pdf'
        referer = 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx'

        with mock.patch.dict(
                sys.modules,
            {
                'selenium': fake_selenium,
                'selenium.webdriver': fake_webdriver
            },
        ), mock.patch.object(
                rbi_sdp_download,
                '_read_completed_download',
                return_value=('/tmp/test.pdf', fake_pdf),
        ):
            result = rbi_sdp_download._fetch_via_selenium(  # pylint: disable=protected-access
                target_url,
                referer=referer,
                validator=rbi_sdp_download._validate_pdf_bytes,  # pylint: disable=protected-access
            )

        self.assertEqual(result, fake_pdf)
        network_enable = ('cdp', 'Network.enable', {})
        set_headers = ('cdp', 'Network.setExtraHTTPHeaders', {
            'headers': {
                'Referer': referer
            }
        })
        get_call = ('get', target_url)
        self.assertIn(network_enable, call_order)
        self.assertIn(set_headers, call_order)
        self.assertIn(get_call, call_order)
        self.assertLess(call_order.index(network_enable),
                        call_order.index(set_headers))
        self.assertLess(call_order.index(set_headers),
                        call_order.index(get_call))

    def test_extract_sdp_tables_raises_on_unparsed_continuation_page(self):
        toc_json = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita NSDP 2011-12 2025-26 65'),
                _row('AGRICULTURE AND ALLIED'),
                _row('20 Land Use 2011-12 2025-26 67'),
            ]
        }]
        page_1 = {
            'data': [
                _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                _row('(Current Prices)'),
                _row('(₹)'),
                _row('Base: 2011-12'),
                _row('State/Union Territory'),
                _row('2023-24 2024-25'),
                _row('Bihar 62,204 69,211'),
            ]
        }
        # Continuation page missing TABLE 19 header -> parse_pdf_table_page returns None.
        broken_page_2 = {
            'data': [
                _row('State/Union Territory'),
                _row('2025-26'),
                _row('Bihar 76,300'),
            ]
        }

        def _fake_read_pdf(pdf_path, pages, **kwargs):
            del pdf_path, kwargs
            if pages == '1-20':
                return toc_json
            if pages == '65-105':
                return [page_1]
            if pages == '65-66':
                return [page_1, broken_page_2]
            raise AssertionError(f'Unexpected read_pdf call: {pages}')

        fake_tabula = types.SimpleNamespace(read_pdf=_fake_read_pdf)
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(sys.modules, {'tabula': fake_tabula}):
                with self.assertRaisesRegex(RuntimeError,
                                            'Failed to parse PDF page 66'):
                    rbi_sdp_preprocess.extract_sdp_tables_from_pdf(
                        '/tmp/fake.pdf', tmpdir)

    def test_extract_sdp_tables_raises_on_page_count_mismatch(self):
        toc_json = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita NSDP 2011-12 2025-26 65'),
                _row('AGRICULTURE AND ALLIED'),
                _row('20 Land Use 2011-12 2025-26 67'),
            ]
        }]
        page_1 = {
            'data': [
                _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                _row('(Current Prices)'),
                _row('(₹)'),
                _row('Base: 2011-12'),
                _row('State/Union Territory'),
                _row('2023-24 2024-25'),
                _row('Bihar 62,204 69,211'),
            ]
        }

        def _fake_read_pdf(pdf_path, pages, **kwargs):
            del pdf_path, kwargs
            if pages == '1-20':
                return toc_json
            if pages == '65-105':
                return [page_1]
            if pages == '65-66':
                return [page_1]  # Missing second page!
            raise AssertionError(f'Unexpected read_pdf call: {pages}')

        fake_tabula = types.SimpleNamespace(read_pdf=_fake_read_pdf)
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(sys.modules, {'tabula': fake_tabula}):
                with self.assertRaisesRegex(RuntimeError,
                                            'page extraction count mismatch'):
                    rbi_sdp_preprocess.extract_sdp_tables_from_pdf(
                        '/tmp/fake.pdf', tmpdir)

    def test_extract_sdp_tables_allows_trailing_section_divider_and_blank(self):
        toc_json = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita NSDP 2011-12 2025-26 65'),
                _row('AGRICULTURE AND ALLIED'),
                _row('20 Land Use 2011-12 2025-26 69'),
            ]
        }]
        page_1 = {
            'data': [
                _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                _row('(Current Prices)'),
                _row('(₹)'),
                _row('Base: 2011-12'),
                _row('State/Union Territory'),
                _row('2023-24 2024-25'),
                _row('Bihar 62,204 69,211'),
            ]
        }
        page_2 = {
            'data': [
                _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                _row('(Current Prices) (Concld.)'),
                _row('(₹)'),
                _row('Base: 2011-12'),
                _row('State/Union Territory'),
                _row('2025-26'),
                _row('Bihar 76,300'),
            ]
        }
        divider_page = {'data': [_row('AGRICULTURE AND ALLIED')]}
        blank_page = {'data': []}

        def _fake_read_pdf(pdf_path, pages, **kwargs):
            del pdf_path, kwargs
            if pages == '1-20':
                return toc_json
            if pages == '65-105':
                return [page_1]
            if pages == '65-68':
                return [page_1, page_2, divider_page, blank_page]
            raise AssertionError(f'Unexpected read_pdf call: {pages}')

        fake_tabula = types.SimpleNamespace(read_pdf=_fake_read_pdf)
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(sys.modules, {'tabula': fake_tabula}):
                published = rbi_sdp_preprocess.extract_sdp_tables_from_pdf(
                    '/tmp/fake.pdf', tmpdir)
            self.assertEqual(len(published), 1)
            wb = openpyxl.load_workbook(published[0])
            self.assertEqual(wb.sheetnames, ['T_19(i)', 'T_19(ii)'])

    def test_parse_split_body_rows_handles_consecutive_wrapped_state_names(
            self):
        split_data = [
            [_cell('TABLE 30:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2011-12 2012-13')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell(''), _cell('26,565 27,265')],
            [_cell('Islands'), _cell('')],
            [_cell('Dadra & Nagar Haveli'),
             _cell('')],
            [_cell(''), _cell('12,345 13,456')],
            [_cell('and Daman & Diu'), _cell('')],
            [_cell('Bihar'), _cell('62,204 69,211')],
            [_cell('-: Not Available.'), _cell('')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_data, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar Islands', ['26,565', '27,265']),
                ('Dadra & Nagar Haveli and Daman & Diu', ['12,345', '13,456']),
                ('Bihar', ['62,204', '69,211']),
            ],
        )

    def test_fetch_via_selenium_cookie_fallback_fails_fast_on_value_error(self):
        legacy_xls = rbi_sdp_download.XLS_OLE_SIGNATURE + b'legacy-xls-body'
        mock_driver = mock.MagicMock()
        mock_driver.get_cookies.return_value = [{
            'name': 'session',
            'value': 'abc'
        }]
        mock_driver.execute_script.return_value = 'Mozilla/5.0 TestAgent'

        fake_webdriver = types.SimpleNamespace(
            ChromeOptions=mock.MagicMock,
            ChromeService=mock.MagicMock,
            Chrome=mock.MagicMock(return_value=mock_driver),
        )
        fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver)

        # Advance monotonic clock so elapsed >= 10s on the first loop iteration.
        time_values = itertools.count(start=100.0, step=11.0)
        with mock.patch.dict(
                sys.modules,
            {
                'selenium': fake_selenium,
                'selenium.webdriver': fake_webdriver
            },
        ), mock.patch.object(
                rbi_sdp_download,
                '_read_completed_download',
                return_value=None,
        ), mock.patch.object(
                rbi_sdp_download,
                '_fetch_via_curl_cffi',
                return_value=legacy_xls,
        ), mock.patch.object(
                rbi_sdp_download.time,
                'monotonic',
                side_effect=lambda: next(time_values),
        ), mock.patch.object(rbi_sdp_download.time, 'sleep') as mock_sleep:
            with self.assertRaises(ValueError):
                rbi_sdp_download._fetch_via_selenium(  # pylint: disable=protected-access
                    'https://rbidocs.rbi.org.in/table.xls',
                    referer='https://www.rbi.org.in/',
                    validator=rbi_sdp_download._validate_excel_bytes,  # pylint: disable=protected-access
                    timeout_secs=60,
                )
        mock_sleep.assert_not_called()
        mock_driver.quit.assert_called_once()

    def test_find_sdp_excel_links_supports_plain_td_titles(self):
        html = """
        <table class="tablebg">
          <tr><td class="tableheader"><b>STATE DOMESTIC PRODUCT</b></td></tr>
          <tr>
            <td style="word-wrap:break-word;">Table 19: Per Capita NSDP</td>
            <td nowrap="">
              <a href="https://rbidocs.rbi.org.in/docs/19T.XLSX?v=1">XLS</a>
              <a href="https://example.org/view?file=19T.XLSX">Ignore</a>
            </td>
          </tr>
          <tr>
            <td>Table 20: Gross State Domestic Product</td>
            <td><a href="https://rbidocs.rbi.org.in/docs/20T.xlsx">XLS</a></td>
          </tr>
          <tr><td class="tableheader"><b>AGRICULTURE AND ALLIED</b></td></tr>
        </table>
        """
        soup = BeautifulSoup(html, 'html.parser')
        links = rbi_sdp_download.find_sdp_excel_links(
            soup, 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx')
        self.assertEqual(len(links), 2)
        self.assertEqual(links[0][0], 19)
        self.assertEqual(links[0][1], 'Table 19: Per Capita NSDP')
        self.assertEqual(links[0][2],
                         'https://rbidocs.rbi.org.in/docs/19T.XLSX?v=1')
        self.assertEqual(links[1][0], 20)

    def test_find_sdp_excel_links_returns_empty_for_plain_td_without_links(
            self):
        html = """
        <table class="tablebg">
          <tr><td class="tableheader"><b>STATE DOMESTIC PRODUCT</b></td></tr>
          <tr><td>Table 19: Per Capita NSDP</td><td nowrap=""></td></tr>
          <tr><td>Table 20: GSDP</td><td nowrap=""></td></tr>
          <tr><td class="tableheader"><b>AGRICULTURE AND ALLIED</b></td></tr>
        </table>
        """
        soup = BeautifulSoup(html, 'html.parser')
        links = rbi_sdp_download.find_sdp_excel_links(
            soup, 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx')
        self.assertEqual(links, [])

    def test_find_sdp_excel_links_raises_on_partial_excel_coverage(self):
        html = """
        <table class="tablebg">
          <tr><td class="tableheader"><b>STATE DOMESTIC PRODUCT</b></td></tr>
          <tr>
            <td>Table 19: Per Capita NSDP</td>
            <td><a href="https://rbidocs.rbi.org.in/docs/19T.XLSX">XLS</a></td>
          </tr>
          <tr>
            <td>Table 20: GSDP</td>
            <td nowrap=""></td>
          </tr>
          <tr><td class="tableheader"><b>AGRICULTURE AND ALLIED</b></td></tr>
        </table>
        """
        soup = BeautifulSoup(html, 'html.parser')
        with self.assertRaisesRegex(RuntimeError, 'Partial Excel links'):
            rbi_sdp_download.find_sdp_excel_links(
                soup, 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx')

    def test_read_completed_download_skips_hidden_chromium_and_crdownload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            hidden_path = os.path.join(tmpdir, '.org.chromium.Chromium.abc123')
            with open(hidden_path, 'wb') as f:
                f.write(_make_valid_pdf_bytes())
            self.assertIsNone(rbi_sdp_download._read_completed_download(tmpdir))  # pylint: disable=protected-access
            os.remove(hidden_path)

            final_path = os.path.join(tmpdir, 'handbook.pdf')
            crdownload_path = os.path.join(tmpdir, 'handbook.pdf.crdownload')
            with open(final_path, 'wb') as f:
                f.write(_make_valid_pdf_bytes())
            with open(crdownload_path, 'wb') as f:
                f.write(b'partial')
            self.assertIsNone(rbi_sdp_download._read_completed_download(tmpdir))  # pylint: disable=protected-access

            os.remove(crdownload_path)
            self.assertEqual(
                rbi_sdp_download._read_completed_download(tmpdir),  # pylint: disable=protected-access
                (final_path, _make_valid_pdf_bytes()),
            )

    def test_validate_excel_and_pdf_reject_truncated_payloads(self):
        truncated_zip = rbi_sdp_download.XLSX_ZIP_SIGNATURE + b'truncated-chunk'
        with self.assertRaisesRegex(RuntimeError, 'Corrupt or truncated Excel'):
            rbi_sdp_download._validate_excel_bytes(  # pylint: disable=protected-access
                truncated_zip, 'https://rbidocs.rbi.org.in/table.xlsx')

        truncated_pdf = rbi_sdp_download.PDF_SIGNATURE + b'1.4\ntruncated'
        with self.assertRaisesRegex(RuntimeError, 'missing trailing %%EOF'):
            rbi_sdp_download._validate_pdf_bytes(  # pylint: disable=protected-access
                truncated_pdf, 'https://rbidocs.rbi.org.in/handbook.pdf')

    def test_fetch_via_selenium_continues_after_invalid_download_payload(self):
        valid_pdf = _make_valid_pdf_bytes(b'1.5 complete')
        mock_driver = mock.MagicMock()
        mock_driver.get_cookies.return_value = []
        fake_webdriver = types.SimpleNamespace(
            ChromeOptions=mock.MagicMock,
            ChromeService=mock.MagicMock,
            Chrome=mock.MagicMock(return_value=mock_driver),
        )
        fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver)
        time_values = itertools.count(start=100.0, step=1.0)
        with mock.patch.dict(
                sys.modules,
            {
                'selenium': fake_selenium,
                'selenium.webdriver': fake_webdriver
            },
        ), mock.patch.object(
                rbi_sdp_download,
                '_read_completed_download',
                side_effect=[
                    ('/tmp/challenge.html', b'<html>challenge</html>'),
                    ('/tmp/handbook.pdf', valid_pdf),
                ],
        ), mock.patch.object(
                rbi_sdp_download.time,
                'monotonic',
                side_effect=lambda: next(time_values),
        ), mock.patch.object(rbi_sdp_download.time, 'sleep'):
            result = rbi_sdp_download._fetch_via_selenium(  # pylint: disable=protected-access
                'https://rbidocs.rbi.org.in/handbook.pdf',
                referer='https://www.rbi.org.in/',
                validator=rbi_sdp_download._validate_pdf_bytes,  # pylint: disable=protected-access
                timeout_secs=30,
            )
        self.assertEqual(result, valid_pdf)

    def test_extract_sdp_tables_retries_split_x_ratios_after_header_error(self):
        toc_json = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita NSDP 2011-12 2025-26 65'),
                _row('AGRICULTURE AND ALLIED'),
                _row('20 Land Use 2011-12 2025-26 66'),
            ]
        }]
        page_1 = {
            'data': [
                _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                _row('(Current Prices)'),
                _row('(₹)'),
                _row('Base: 2011-12'),
                [_cell('State/Union Territory', left=80.0, width=70.0)],
                [_cell('2023-24 2024-25', left=190.0, width=100.0)],
                _row('Andaman & Nicobar'),
                _row('26,044Islands26,565'),
            ]
        }
        # First split_x (ratio=0.35 -> 164.0) clips the year header.
        clipped_split = {
            'data': [
                [_cell('State/Union Territory'),
                 _cell('')],
                [_cell('2023'), _cell('-24 2024-25')],
            ]
        }
        # Second split_x (ratio=0.25 -> 160.0) succeeds cleanly.
        good_split = {
            'data': [
                [_cell('State/Union Territory'),
                 _cell('')],
                [_cell(''), _cell('2023-24 2024-25')],
                [_cell('Andaman & Nicobar'),
                 _cell('')],
                [_cell(''), _cell('26,565 26,044')],
                [_cell('Islands'), _cell('')],
            ]
        }
        seen_columns: list[list[float]] = []

        def _fake_read_pdf(pdf_path, pages, **kwargs):
            del pdf_path
            if pages == '1-20':
                return toc_json
            if pages == '65-105':
                return [page_1]
            if pages == '65-65':
                return [page_1]
            if pages == '65' and kwargs.get('columns'):
                seen_columns.append(kwargs['columns'])
                if len(seen_columns) == 1:
                    return [clipped_split]
                return [good_split]
            raise AssertionError(f'Unexpected read_pdf call: {pages} {kwargs}')

        fake_tabula = types.SimpleNamespace(read_pdf=_fake_read_pdf)
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(sys.modules, {'tabula': fake_tabula}):
                published = rbi_sdp_preprocess.extract_sdp_tables_from_pdf(
                    '/tmp/fake.pdf', tmpdir)
            self.assertEqual(len(published), 1)
            self.assertEqual(len(seen_columns), 2)
            self.assertNotEqual(seen_columns[0], seen_columns[1])

    def test_extract_sdp_tables_deduplicates_fallback_split_x(self):
        toc_json = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita NSDP 2011-12 2025-26 65'),
                _row('AGRICULTURE AND ALLIED'),
                _row('20 Land Use 2011-12 2025-26 66'),
            ]
        }]
        # Missing left/width geometry -> compute_split_x returns 160.0 for all ratios.
        page_1 = {
            'data': [
                _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                _row('(Current Prices)'),
                _row('(₹)'),
                _row('Base: 2011-12'),
                _row('2023-24 2024-25'),
                _row('Unparseable wrapped row'),
            ]
        }
        split_calls = 0

        def _fake_read_pdf(pdf_path, pages, **kwargs):
            nonlocal split_calls
            del pdf_path
            if pages == '1-20':
                return toc_json
            if pages == '65-105':
                return [page_1]
            if pages == '65-65':
                return [page_1]
            if pages == '65' and kwargs.get('columns'):
                split_calls += 1
                return [{'data': [[_cell('bad'), _cell('header')]]}]
            raise AssertionError(f'Unexpected read_pdf call: {pages} {kwargs}')

        fake_tabula = types.SimpleNamespace(read_pdf=_fake_read_pdf)
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(sys.modules, {'tabula': fake_tabula}):
                with self.assertRaisesRegex(RuntimeError, 'split_x=160.0'):
                    rbi_sdp_preprocess.extract_sdp_tables_from_pdf(
                        '/tmp/fake.pdf', tmpdir)
        self.assertEqual(split_calls, 1)

    def test_parse_toc_sdp_tables_edge_cases(self):
        toc_pages = [
            {
                'data': [
                    _row('CONTENTS'),
                    _row('STATE DOMESTIC PRODUCT'),
                    _row('19 Per Capita Net State Domestic Product'),
                    _row('(Current Prices) 2011-12'),
                    _row('2025-26 65'),
                    _row('20 Gross State Domestic Product'),
                    _row('2011 2025 67'),
                ]
            },
            {
                'data': [
                    _row('STATE DOMESTIC PRODUCT'),
                    _row('21 Net State Value Added 2011-12 2025-26 69'),
                    _row('AGRICULTURE AND ALLIED'),
                    _row('22 Land Use 2011-12 2025-26 71'),
                ]
            },
        ]
        tables, next_page = rbi_sdp_preprocess.parse_toc_sdp_tables(toc_pages)
        self.assertEqual(tables, [(19, 65), (20, 67), (21, 69)])
        self.assertEqual(next_page, 71)

    def test_extract_sdp_tables_clamps_bounds_to_pdf_page_count(self):
        toc_json = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita NSDP 2011-12 2025-26 65'),
            ]
        }]
        page_1 = {
            'data': [
                _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                _row('(Current Prices)'),
                _row('(₹)'),
                _row('Base: 2011-12'),
                _row('State/Union Territory'),
                _row('2023-24 2024-25'),
                _row('Bihar 62,204 69,211'),
            ]
        }
        page_2 = {
            'data': [
                _row('TABLE 19: PER CAPITA NET STATE DOMESTIC PRODUCT'),
                _row('(Current Prices) (Concld.)'),
                _row('(₹)'),
                _row('Base: 2011-12'),
                _row('State/Union Territory'),
                _row('2025-26'),
                _row('Bihar 76,300'),
            ]
        }
        requested_ranges: list[str] = []

        def _fake_read_pdf(pdf_path, pages, **kwargs):
            del pdf_path, kwargs
            requested_ranges.append(pages)
            if pages == '1-20':
                return toc_json
            if pages == '65-66':
                return [page_1, page_2]
            raise AssertionError(f'Unexpected out-of-bounds read_pdf: {pages}')

        fake_tabula = types.SimpleNamespace(read_pdf=_fake_read_pdf)
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch.dict(sys.modules, {'tabula': fake_tabula}), \
                    mock.patch.object(
                        rbi_sdp_preprocess,
                        '_get_pdf_page_count',
                        return_value=66,
                    ):
                published = rbi_sdp_preprocess.extract_sdp_tables_from_pdf(
                    '/tmp/fake.pdf', tmpdir)
            self.assertEqual(len(published), 1)
            self.assertEqual(requested_ranges, ['1-20', '65-66', '65-66'])

    def test_get_pdf_page_count_reads_minimal_pdf(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = os.path.join(tmpdir, 'sample.pdf')
            with open(pdf_path, 'wb') as f:
                f.write(_make_valid_pdf_bytes())
            fake_reader = mock.MagicMock()
            fake_reader.pages = [object(), object(), object()]
            fake_pypdf = types.SimpleNamespace(PdfReader=mock.MagicMock(
                return_value=fake_reader))
            with mock.patch.dict(sys.modules, {'pypdf': fake_pypdf}):
                self.assertEqual(
                    rbi_sdp_preprocess._get_pdf_page_count(pdf_path), 3)  # pylint: disable=protected-access

    def test_parse_split_body_rows_single_year_column_integer_value(self):
        split_data = [
            [_cell('TABLE 32:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2026-27')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell(''), _cell('244')],
            [_cell('Islands'), _cell('')],
            [_cell('Goa'), _cell('512')],
            [_cell(''), _cell('80')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_data, ['2026-27'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar Islands', ['244']),
                ('Goa', ['512']),
            ],
        )

    def test_fetch_binary_fails_fast_on_404_and_410(self):
        for status_code in (404, 410):
            mock_session = mock.MagicMock(spec=requests.Session)
            mock_session.get.return_value = _make_response(
                status_code, b'Gone or Missing')
            with mock.patch.object(
                    rbi_sdp_download,
                    '_fetch_via_curl_cffi',
            ) as mock_cffi, mock.patch.object(
                    rbi_sdp_download,
                    '_fetch_via_selenium',
            ) as mock_sel:
                with self.assertRaises(rbi_sdp_download.PermanentHttpError):
                    rbi_sdp_download.fetch_binary_with_fallbacks(
                        mock_session,
                        'https://rbidocs.rbi.org.in/missing.pdf',
                        validator=rbi_sdp_download._validate_pdf_bytes,  # pylint: disable=protected-access
                    )
            mock_cffi.assert_not_called()
            mock_sel.assert_not_called()

    def test_fetch_url_chains_request_exception(self):
        mock_session = mock.MagicMock(spec=requests.Session)
        cause = requests.exceptions.ConnectionError('connection reset')
        mock_session.get.side_effect = cause
        with mock.patch.object(rbi_sdp_download.time, 'sleep'):
            with self.assertRaises(RuntimeError) as ctx:
                rbi_sdp_download.fetch_url(
                    mock_session,
                    'https://example.org/test',
                    retries=2,
                    backoff_secs=0.01,
                )
        self.assertIs(ctx.exception.__cause__, cause)

    def test_download_state_tables_closes_session_and_removes_stale_pdfs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, 'config.json')
            out_dir = os.path.join(tmpdir, 'source_files')
            os.makedirs(out_dir, exist_ok=True)
            stale_pdf = os.path.join(out_dir, 'old_handbook.pdf')
            with open(stale_pdf, 'wb') as f:
                f.write(_make_valid_pdf_bytes())
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump(
                    {
                        'base_url':
                            'https://www.rbi.org.in/Scripts/AnnualPublications.aspx',
                        'download_dir':
                            out_dir,
                    },
                    f,
                )

            fake_xlsx = _make_valid_xlsx_bytes()
            mock_session = mock.MagicMock(spec=requests.Session)
            mock_session.get.side_effect = [
                _make_response(200, SAMPLE_EXCEL_HTML.encode('utf-8')),
                _make_response(200, fake_xlsx),
                _make_response(200, fake_xlsx),
            ]
            with mock.patch.object(
                    rbi_sdp_download,
                    'create_retry_session',
                    return_value=mock_session,
            ):
                published = rbi_sdp_download.download_state_tables(
                    config_path=cfg_path,
                    output_dir_override=out_dir,
                )
            self.assertEqual(len(published), 2)
            mock_session.close.assert_called_once()
            self.assertFalse(os.path.exists(stale_pdf))

    def test_parse_pdf_table_page_single_year_column_no_truncation(self):
        page_data = [
            _row('TABLE 32: GROSS STATE VALUE ADDED'),
            _row('(Constant Prices)'),
            _row('(₹ Lakh)'),
            _row('Base: 2011-12'),
            _row('State/Union Territory'),
            _row('2026-27'),
            _row('Andhra Pradesh 52,04,052'),
            _row('244'),
            _row('Andaman & Nicobar'),
            _row('Islands'),
            _row('Bihar 62,204'),
            _row('Goa 512'),
            _row('80'),
        ]
        parsed = rbi_sdp_preprocess.parse_pdf_table_page(page_data)
        self.assertIsNotNone(parsed)
        self.assertIn('244', parsed['unparsed'])
        self.assertIn(('Bihar', ['62,204']), parsed['rows'])
        self.assertIn(('Goa', ['512']), parsed['rows'])

    def test_parse_split_body_rows_single_year_column_value_before_state(self):
        split_data = [
            [_cell('TABLE 32:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2026-27')],
            [_cell('Andhra Pradesh'),
             _cell('52,04,052')],
            [_cell(''), _cell('244')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell('Islands'), _cell('')],
            [_cell('Bihar'), _cell('62,204')],
            [_cell('Goa'), _cell('512')],
            [_cell(''), _cell('80')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_data, ['2026-27'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andhra Pradesh', ['52,04,052']),
                ('Andaman & Nicobar Islands', ['244']),
                ('Bihar', ['62,204']),
                ('Goa', ['512']),
            ],
        )

    def test_parse_split_body_rows_consecutive_wrapped_values_on_second_line(
            self):
        split_data = [
            [_cell('TABLE 30:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2011-12 2012-13')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell(''), _cell('26,565 27,265')],
            [_cell('Dadra & Nagar Haveli'),
             _cell('')],
            [_cell('and Daman & Diu'),
             _cell('12,345 13,456')],
            [_cell('Bihar'), _cell('62,204 69,211')],
            [_cell('-: Not Available.'), _cell('')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_data, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar', ['26,565', '27,265']),
                ('Dadra & Nagar Haveli and Daman & Diu', ['12,345', '13,456']),
                ('Bihar', ['62,204', '69,211']),
            ],
        )

    def test_parse_toc_sdp_tables_after_state_rejects_year_and_shifted_table(
            self):
        toc_with_year_wrap = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('52 Per Capita NSDP 2011-12 2025-26 130'),
                _row('AGRICULTURE AND ALLIED'),
                _row('53 Irrigated Area'),
                _row('(2011-12 to 2024'),
                _row('2024-25 132'),
            ]
        }]
        tables, next_page = rbi_sdp_preprocess.parse_toc_sdp_tables(
            toc_with_year_wrap)
        self.assertEqual(tables, [(52, 130)])
        self.assertEqual(next_page, 132)

        toc_with_missing_first_after_page = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('52 Per Capita NSDP 2011-12 2025-26 130'),
                _row('AGRICULTURE AND ALLIED'),
                _row('53 Irrigated Area'),
                _row('54 Other Table 2011-12 2024-25 140'),
            ]
        }]
        tables, next_page = rbi_sdp_preprocess.parse_toc_sdp_tables(
            toc_with_missing_first_after_page)
        self.assertEqual(tables, [(52, 130)])
        self.assertIsNone(next_page)

    def test_find_sdp_excel_links_rejects_partial_with_unnumbered_link(self):
        html = """
        <table class="tablebg">
          <tr><td class="tableheader"><b>STATE DOMESTIC PRODUCT</b></td></tr>
          <tr>
            <td>Table 19: Per Capita NSDP</td>
            <td><a href="https://rbidocs.rbi.org.in/docs/19T.XLSX">XLS</a></td>
          </tr>
          <tr>
            <td>Table 20: GSDP</td>
            <td nowrap=""></td>
          </tr>
          <tr>
            <td><a class="link2" href="PublicationsView.aspx?id=99">Appendix A: Explanatory Notes</a></td>
            <td><a href="https://rbidocs.rbi.org.in/docs/appA.XLSX">XLS</a></td>
          </tr>
          <tr><td class="tableheader"><b>AGRICULTURE AND ALLIED</b></td></tr>
        </table>
        """
        soup = BeautifulSoup(html, 'html.parser')
        with self.assertRaisesRegex(RuntimeError, 'Partial Excel links'):
            rbi_sdp_download.find_sdp_excel_links(
                soup, 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx')

    def test_find_handbook_pdf_url_ignores_single_table_pdfs(self):
        html_single_tables_only = """
        <table class="tablebg">
          <tr><td>Foreword</td><td><a href="https://rbidocs.rbi.org.in/PDFs/FOREWORD.PDF">PDF</a></td></tr>
          <tr><td>Contents</td><td><a href="https://rbidocs.rbi.org.in/PDFs/CONTENTS.PDF">PDF</a></td></tr>
          <tr>
            <td>Table 1: Total Population</td>
            <td><a href="https://rbidocs.rbi.org.in/PDFs/1T_HSI30112026TEST.PDF">PDF</a></td>
          </tr>
        </table>
        """
        soup = BeautifulSoup(html_single_tables_only, 'html.parser')
        self.assertIsNone(
            rbi_sdp_download.find_handbook_pdf_url(
                soup, 'https://www.rbi.org.in/Scripts/AnnualPublications.aspx'))

        html_with_hsis_fallback = """
        <table class="tablebg">
          <tr>
            <td>Full Publication 2025-26</td>
            <td><a href="https://rbidocs.rbi.org.in/PDFs/0HSIS30112026_FULL.PDF">PDF</a></td>
          </tr>
        </table>
        """
        soup_hsis = BeautifulSoup(html_with_hsis_fallback, 'html.parser')
        self.assertEqual(
            rbi_sdp_download.find_handbook_pdf_url(
                soup_hsis,
                'https://www.rbi.org.in/Scripts/AnnualPublications.aspx'),
            'https://rbidocs.rbi.org.in/PDFs/0HSIS30112026_FULL.PDF',
        )

    def test_validate_excel_rejects_non_xlsx_zip_and_zlib_error(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('error.txt', 'not an xlsx workbook')
        with self.assertRaisesRegex(RuntimeError, 'missing required XLSX'):
            rbi_sdp_download._validate_excel_bytes(  # pylint: disable=protected-access
                buf.getvalue(), 'https://rbidocs.rbi.org.in/table.xlsx')

        valid_xlsx = _make_valid_xlsx_bytes()
        with mock.patch.object(
                zipfile.ZipFile,
                'testzip',
                side_effect=zlib.error('corrupt deflate stream'),
        ):
            with self.assertRaisesRegex(RuntimeError, 'Corrupt or truncated'):
                rbi_sdp_download._validate_excel_bytes(  # pylint: disable=protected-access
                    valid_xlsx, 'https://rbidocs.rbi.org.in/table.xlsx')

    def test_fetch_via_selenium_skips_renav_while_downloading_and_retries_cookies(
            self):
        valid_pdf = _make_valid_pdf_bytes(b'1.5 delayed-cookie-pdf')
        mock_driver = mock.MagicMock()
        # Cookies empty at t=11s, available at t=13s.
        mock_driver.get_cookies.side_effect = [
            [],
            [{
                'name': 'waf',
                'value': 'ok'
            }],
        ]
        mock_driver.execute_script.return_value = 'Mozilla/5.0 Test'
        fake_webdriver = types.SimpleNamespace(
            ChromeOptions=mock.MagicMock,
            ChromeService=mock.MagicMock,
            Chrome=mock.MagicMock(return_value=mock_driver),
        )
        fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver)
        # Step 1: in-progress at t=16s (skip cookie + skip re-nav).
        # Step 2: no download at t=17s, cookies empty (do NOT disable cookies).
        # Step 3: no download at t=18s, cookies arrive -> cookie fetch succeeds.
        time_values = iter([100.0, 116.0, 116.0, 117.0, 117.0, 118.0, 118.0])
        with mock.patch.dict(
                sys.modules,
            {
                'selenium': fake_selenium,
                'selenium.webdriver': fake_webdriver
            },
        ), mock.patch.object(
                rbi_sdp_download,
                '_read_completed_download',
                return_value=None,
        ), mock.patch.object(
                rbi_sdp_download,
                '_has_in_progress_download',
                side_effect=[True, False, False],
        ), mock.patch.object(
                rbi_sdp_download,
                '_fetch_via_curl_cffi',
                return_value=valid_pdf,
        ) as mock_cffi, mock.patch.object(
                rbi_sdp_download.time,
                'monotonic',
                side_effect=lambda: next(time_values),
        ), mock.patch.object(rbi_sdp_download.time, 'sleep'):
            result = rbi_sdp_download._fetch_via_selenium(  # pylint: disable=protected-access
                'https://rbidocs.rbi.org.in/handbook.pdf',
                referer='https://www.rbi.org.in/',
                validator=rbi_sdp_download._validate_pdf_bytes,  # pylint: disable=protected-access
                timeout_secs=60,
            )
        self.assertEqual(result, valid_pdf)
        mock_cffi.assert_called_once()
        # Only initial get + 1 re-nav (at step 2 when download was not active).
        self.assertEqual(mock_driver.get.call_count, 2)

    def test_parse_toc_sdp_tables_raises_on_unresolved_pending_table(self):
        toc_before_next_table = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita Net State Domestic Product'),
                _row('20 Gross State Domestic Product 2011-12 2025-26 67'),
            ]
        }]
        with self.assertRaisesRegex(RuntimeError, 'Unresolved TOC entry'):
            rbi_sdp_preprocess.parse_toc_sdp_tables(toc_before_next_table)

        toc_before_section = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita Net State Domestic Product'),
                _row('AGRICULTURE AND ALLIED'),
            ]
        }]
        with self.assertRaisesRegex(RuntimeError, 'Unresolved TOC entry'):
            rbi_sdp_preprocess.parse_toc_sdp_tables(toc_before_section)

        toc_at_eof = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita Net State Domestic Product'),
            ]
        }]
        with self.assertRaisesRegex(RuntimeError, 'Unresolved TOC entry'):
            rbi_sdp_preprocess.parse_toc_sdp_tables(toc_at_eof)

    def test_parse_toc_sdp_tables_rejects_year_leading_lines_and_after_wrap(
            self):
        toc_pages = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita NSDP 2011-12 2025-26 65'),
                _row('2011 Base Year Revision Note 70'),
                _row('20 GSDP 2011-12 2025-26 67'),
                _row('AGRICULTURE AND ALLIED'),
                _row('2011 Base Year Revision Note 133'),
                _row('21 Land Use'),
                _row('2011 Revision Note 2024'),
                _row('2024-25 69'),
            ]
        }]
        tables, next_page = rbi_sdp_preprocess.parse_toc_sdp_tables(toc_pages)
        self.assertEqual(tables, [(19, 65), (20, 67)])
        self.assertEqual(next_page, 69)

    def test_parse_split_body_rows_footer_lookahead_3line_and_word_boundary(
            self):
        # 1. Trailing continuation followed by '(Continued)' and page number.
        split_with_footer = [
            [_cell('TABLE 30:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2011-12 2012-13')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell(''), _cell('26,565 27,265')],
            [_cell('Islands'), _cell('')],
            [_cell(''), _cell('(Continued)')],
            [_cell(''), _cell('87')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_with_footer, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(rows,
                         [('Andaman & Nicobar Islands', ['26,565', '27,265'])])

        # 2. 3-line wrapped state followed by single-line state.
        split_3line = [
            [_cell('TABLE 30:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2011-12 2012-13')],
            [_cell('Dadra &'), _cell('')],
            [_cell('Nagar Haveli'), _cell('')],
            [_cell(''), _cell('12,345 13,456')],
            [_cell('& Diu'), _cell('')],
            [_cell('Goa'), _cell('512 612')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_3line, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Dadra & Nagar Haveli & Diu', ['12,345', '13,456']),
                ('Goa', ['512', '612']),
            ],
        )

        # 3. Word-boundary check: 'Island' ending in 'and' stays attached.
        split_island = [
            [_cell('TABLE 30:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2011-12 2012-13')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell(''), _cell('26,565 27,265')],
            [_cell('Island'), _cell('')],
            [_cell('Goa'), _cell('512 612')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_island, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar Island', ['26,565', '27,265']),
                ('Goa', ['512', '612']),
            ],
        )

        # 4. 1-year-column terminal page number after wrapped state does not
        # fabricate a fake value row.
        split_1col_terminal_footer = [
            [_cell('TABLE 32:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2026-27')],
            [_cell('Goa'), _cell('512')],
            [_cell('Islands'), _cell('')],
            [_cell(''), _cell('80')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_1col_terminal_footer, ['2026-27'])
        self.assertEqual(rows, [('Goa', ['512'])])
        self.assertEqual(unparsed, [('Islands', '')])

    def test_validate_excel_wraps_zipfile_value_and_unicode_errors(self):
        # Legacy .xls raises dedicated UnsupportedExcelFormatError sentinel.
        with self.assertRaises(rbi_sdp_download.UnsupportedExcelFormatError):
            rbi_sdp_download._validate_excel_bytes(  # pylint: disable=protected-access
                rbi_sdp_download.XLS_OLE_SIGNATURE + b'\x00' * 16,
                'https://rbidocs.rbi.org.in/table.xls',
            )

        valid_xlsx = _make_valid_xlsx_bytes()
        # Corrupt EOCD offset ValueError and UTF-8 filename UnicodeDecodeError
        # must be wrapped as retryable RuntimeError, not leak ValueError.
        for zip_exc in (
                ValueError('negative seek value -8'),
                UnicodeDecodeError('utf-8', b'\xff', 0, 1,
                                   'invalid start byte'),
        ):
            with mock.patch.object(
                    zipfile,
                    'ZipFile',
                    side_effect=zip_exc,
            ):
                with self.assertRaisesRegex(RuntimeError,
                                            'Corrupt or truncated'):
                    rbi_sdp_download._validate_excel_bytes(  # pylint: disable=protected-access
                        valid_xlsx, 'https://rbidocs.rbi.org.in/table.xlsx')

        # fetch_binary_with_fallbacks retries via curl_cffi on corrupt ZIP
        # ValueError instead of fast-failing like legacy .xls.
        mock_session = mock.MagicMock()
        bad_resp = mock.MagicMock(status_code=200, content=valid_xlsx)
        with mock.patch.object(rbi_sdp_download,
                               'fetch_url',
                               return_value=bad_resp), mock.patch.object(
                                   rbi_sdp_download,
                                   '_fetch_via_curl_cffi',
                                   return_value=valid_xlsx,
                               ) as mock_cffi, mock.patch.object(
                                   zipfile,
                                   'ZipFile',
                                   side_effect=[
                                       ValueError('negative seek value -8'),
                                       zipfile.ZipFile(io.BytesIO(valid_xlsx)),
                                   ],
                               ):
            result = rbi_sdp_download.fetch_binary_with_fallbacks(
                mock_session,
                'https://rbidocs.rbi.org.in/table.xlsx',
                validator=rbi_sdp_download._validate_excel_bytes,  # pylint: disable=protected-access
            )
        self.assertEqual(result, valid_xlsx)
        mock_cffi.assert_called_once()

        # Legacy .xls still fast-fails with 0 curl_cffi/selenium calls.
        xls_resp = mock.MagicMock(
            status_code=200,
            content=rbi_sdp_download.XLS_OLE_SIGNATURE + b'\x00' * 16,
        )
        with mock.patch.object(
                rbi_sdp_download, 'fetch_url',
                return_value=xls_resp), mock.patch.object(
                    rbi_sdp_download,
                    '_fetch_via_curl_cffi') as mock_cffi_xls, mock.patch.object(
                        rbi_sdp_download,
                        '_fetch_via_selenium') as mock_sel_xls:
            with self.assertRaises(
                    rbi_sdp_download.UnsupportedExcelFormatError):
                rbi_sdp_download.fetch_binary_with_fallbacks(
                    mock_session,
                    'https://rbidocs.rbi.org.in/table.xls',
                    validator=rbi_sdp_download._validate_excel_bytes,  # pylint: disable=protected-access
                )
        mock_cffi_xls.assert_not_called()
        mock_sel_xls.assert_not_called()

    def test_parse_toc_pending_wrapped_table_and_after_section_heading(self):
        # In IN_SDP, unresolved Table 19 before wrapped Table 20 must raise.
        toc_in_sdp_wrapped = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('19 Per Capita Net State Domestic Product'),
                _row('20 Gross State Domestic Product'),
                _row('2011-12 2025-26 67'),
            ]
        }]
        with self.assertRaisesRegex(RuntimeError, 'Unresolved TOC entry'):
            rbi_sdp_preprocess.parse_toc_sdp_tables(toc_in_sdp_wrapped)

        # In AFTER, unresolved Table 53 before wrapped Table 54 returns None.
        toc_after_wrapped = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('52 Per Capita NSDP 2011-12 2025-26 130'),
                _row('AGRICULTURE AND ALLIED'),
                _row('53 Irrigated Area'),
                _row('54 Net Sown Area'),
                _row('2011-12 2024-25 137'),
            ]
        }]
        tables, next_page = rbi_sdp_preprocess.parse_toc_sdp_tables(
            toc_after_wrapped)
        self.assertEqual(tables, [(52, 130)])
        self.assertIsNone(next_page)

        # In AFTER, unresolved Table 53 before next section heading returns None.
        toc_after_section = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('52 Per Capita NSDP 2011-12 2025-26 130'),
                _row('AGRICULTURE AND ALLIED'),
                _row('53 Irrigated Area'),
                _row('ENVIRONMENT'),
                _row('60 Forest Cover 2011-12 2024-25 160'),
            ]
        }]
        tables, next_page = rbi_sdp_preprocess.parse_toc_sdp_tables(
            toc_after_section)
        self.assertEqual(tables, [(52, 130)])
        self.assertIsNone(next_page)

        # In AFTER, a wrapped section heading before the first table must NOT
        # abort next_section_page discovery.
        toc_after_wrapped_heading = [{
            'data': [
                _row('CONTENTS'),
                _row('STATE DOMESTIC PRODUCT'),
                _row('52 Per Capita NSDP 2011-12 2025-26 130'),
                _row('AGRICULTURE AND ALLIED'),
                _row('ACTIVITIES'),
                _row('53 Irrigated Area 2011-12 2024-25 135'),
            ]
        }]
        tables, next_page = rbi_sdp_preprocess.parse_toc_sdp_tables(
            toc_after_wrapped_heading)
        self.assertEqual(tables, [(52, 130)])
        self.assertEqual(next_page, 135)

    def test_parse_split_body_rows_1above_2below_and_1col_value_before_state(
            self):
        # 1. 1-above-2-below 3-line wrap followed by single-line & wrapped rows.
        split_1above_2below = [
            [_cell('TABLE 30:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2011-12 2012-13')],
            [_cell('Dadra &'), _cell('')],
            [_cell(''), _cell('12,345 13,456')],
            [_cell('Nagar Haveli'), _cell('')],
            [_cell('and Daman & Diu'), _cell('')],
            [_cell('Goa'), _cell('512 612')],
            [_cell('Jammu &'), _cell('')],
            [_cell(''), _cell('100 200')],
            [_cell('Kashmir'), _cell('')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_1above_2below, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Dadra & Nagar Haveli and Daman & Diu', ['12,345', '13,456']),
                ('Goa', ['512', '612']),
                ('Jammu & Kashmir', ['100', '200']),
            ],
        )

        # 2. 1-col consecutive value-before-state rows + standard RBI formats
        # (comma-formatted, dash, decimal, negative).
        split_1col_vbf = [
            [_cell('TABLE 32:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2025-26')],
            [_cell(''), _cell('244')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell('Islands'), _cell('')],
            [_cell(''), _cell('512')],
            [_cell('Goa'), _cell('')],
            [_cell(''), _cell('26,565')],
            [_cell('Andhra Pradesh'), _cell('')],
            [_cell(''), _cell('-')],
            [_cell('Bihar'), _cell('')],
            [_cell(''), _cell('244.5')],
            [_cell('Kerala'), _cell('')],
            [_cell(''), _cell('-404')],
            [_cell('Sikkim'), _cell('')],
            [_cell(''), _cell('104')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_1col_vbf, ['2025-26'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar Islands', ['244']),
                ('Goa', ['512']),
                ('Andhra Pradesh', ['26,565']),
                ('Bihar', ['-']),
                ('Kerala', ['244.5']),
                ('Sikkim', ['-404']),
            ],
        )

        # 3. Multi-column wrapped state followed by a 2-above wrapped state.
        split_multi_adjacent = [
            [_cell('TABLE 30:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2011-12 2012-13')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell(''), _cell('26,565 27,265')],
            [_cell('Islands'), _cell('')],
            [_cell('Dadra &'), _cell('')],
            [_cell('Nagar Haveli'), _cell('')],
            [_cell(''), _cell('12,345 13,456')],
            [_cell('& Diu'), _cell('')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_multi_adjacent, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar Islands', ['26,565', '27,265']),
                ('Dadra & Nagar Haveli & Diu', ['12,345', '13,456']),
            ],
        )

        # 4. Single-column wrapped state followed by capitalized wrapped state.
        split_1col_adjacent = [
            [_cell('TABLE 32:'),
             _cell('GROSS STATE VALUE ADDED')],
            [_cell('State/Union Territory'),
             _cell('')],
            [_cell(''), _cell('2025-26')],
            [_cell('Jammu &'), _cell('')],
            [_cell(''), _cell('100')],
            [_cell('Kashmir'), _cell('')],
            [_cell('Andaman & Nicobar'), _cell('')],
            [_cell(''), _cell('244')],
            [_cell('Islands'), _cell('')],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_1col_adjacent, ['2025-26'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Jammu & Kashmir', ['100']),
                ('Andaman & Nicobar Islands', ['244']),
            ],
        )

    def test_fetch_via_selenium_rechecks_downloads_after_cookie_fetch_failure(
            self):
        valid_pdf = _make_valid_pdf_bytes(b'1.5 completed-during-cookie-fetch')
        mock_driver = mock.MagicMock()
        mock_driver.get_cookies.return_value = [{'name': 'waf', 'value': 'ok'}]
        mock_driver.execute_script.return_value = 'Mozilla/5.0 Test'
        fake_webdriver = types.SimpleNamespace(
            ChromeOptions=mock.MagicMock,
            ChromeService=mock.MagicMock,
            Chrome=mock.MagicMock(return_value=mock_driver),
        )
        fake_selenium = types.SimpleNamespace(webdriver=fake_webdriver)
        # Iter 1 at t=16s: no completed file, no in-progress file; cookie fetch
        # runs and fails while Chromium finishes downloading. Because we
        # `continue`, iter 2 reads the completed file without calling
        # driver.get() a second time.
        time_values = iter([100.0, 116.0, 116.0, 117.0])
        with mock.patch.dict(
                sys.modules,
            {
                'selenium': fake_selenium,
                'selenium.webdriver': fake_webdriver
            },
        ), mock.patch.object(
                rbi_sdp_download,
                '_read_completed_download',
                side_effect=[None, ('/tmp/handbook.pdf', valid_pdf)],
        ), mock.patch.object(
                rbi_sdp_download,
                '_has_in_progress_download',
                return_value=False,
        ), mock.patch.object(
                rbi_sdp_download,
                '_fetch_via_curl_cffi',
                side_effect=RuntimeError('403 challenged'),
        ) as mock_cffi, mock.patch.object(
                rbi_sdp_download.time,
                'monotonic',
                side_effect=lambda: next(time_values),
        ), mock.patch.object(rbi_sdp_download.time, 'sleep'):
            result = rbi_sdp_download._fetch_via_selenium(  # pylint: disable=protected-access
                'https://rbidocs.rbi.org.in/handbook.pdf',
                referer='https://www.rbi.org.in/',
                validator=rbi_sdp_download._validate_pdf_bytes,  # pylint: disable=protected-access
                timeout_secs=60,
            )
        self.assertEqual(result, valid_pdf)
        mock_cffi.assert_called_once()
        # Only the initial driver.get(url); no stale re-navigation after failure.
        self.assertEqual(mock_driver.get.call_count, 1)

    def test_parse_split_body_rows_vertical_coords_1col_and_1above_2below(self):
        # 1. 1-col value-before-state followed by capitalized wrapped state
        #    (no trailing conjunction, capitalized third line).
        split_1col_vbf_then_wrapped = [
            [
                _cell('TABLE 32:', top=10.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0)
            ],
            [_cell('State/Union Territory', top=25.0),
             _cell('', top=25.0)],
            [_cell('', top=40.0),
             _cell('2025-26', top=40.0)],
            [_cell('', top=100.0),
             _cell('100', top=100.0)],
            [_cell('Goa', top=102.0),
             _cell('', top=102.0)],
            [_cell('Andaman & Nicobar', top=120.0),
             _cell('', top=120.0)],
            [_cell('', top=125.0),
             _cell('244', top=125.0)],
            [_cell('Islands', top=130.0),
             _cell('', top=130.0)],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_1col_vbf_then_wrapped, ['2025-26'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Goa', ['100']),
                ('Andaman & Nicobar Islands', ['244']),
            ],
        )

        # 2. 1-col 1-above-0-below followed by capitalized wrapped state.
        split_1col_1above_then_wrapped = [
            [
                _cell('TABLE 32:', top=10.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0)
            ],
            [_cell('State/Union Territory', top=25.0),
             _cell('', top=25.0)],
            [_cell('', top=40.0),
             _cell('2025-26', top=40.0)],
            [_cell('Goa', top=100.0),
             _cell('', top=100.0)],
            [_cell('', top=102.0),
             _cell('100', top=102.0)],
            [_cell('Andaman & Nicobar', top=120.0),
             _cell('', top=120.0)],
            [_cell('', top=125.0),
             _cell('244', top=125.0)],
            [_cell('Islands', top=130.0),
             _cell('', top=130.0)],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_1col_1above_then_wrapped, ['2025-26'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Goa', ['100']),
                ('Andaman & Nicobar Islands', ['244']),
            ],
        )

        # 3. Multi-column 1-above-2-below 3-line wrap with capitalized second
        #    trailing line and no trailing conjunction on the first trailing
        #    line.
        split_multi_1above_2below_cap = [
            [
                _cell('TABLE 30:', top=10.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0)
            ],
            [_cell('State/Union Territory', top=25.0),
             _cell('', top=25.0)],
            [_cell('', top=40.0),
             _cell('2011-12 2012-13', top=40.0)],
            [_cell('Andaman &', top=100.0),
             _cell('', top=100.0)],
            [_cell('', top=105.0),
             _cell('100 200', top=105.0)],
            [_cell('Nicobar', top=110.0),
             _cell('', top=110.0)],
            [_cell('Islands', top=119.0),
             _cell('', top=119.0)],
            [_cell('Goa', top=137.0),
             _cell('512 612', top=137.0)],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_multi_1above_2below_cap, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar Islands', ['100', '200']),
                ('Goa', ['512', '612']),
            ],
        )

        # 4. Orphan state line separated by inter-row gaps from two complete
        #    single-line rows stays unparsed rather than silently merging.
        split_orphan_between_complete = [
            [
                _cell('TABLE 30:', top=10.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0)
            ],
            [_cell('State/Union Territory', top=25.0),
             _cell('', top=25.0)],
            [_cell('', top=40.0),
             _cell('2011-12 2012-13', top=40.0)],
            [_cell('Goa', top=100.0),
             _cell('512 612', top=100.0)],
            [_cell('Orphan State', top=120.0),
             _cell('', top=120.0)],
            [_cell('Kerala', top=140.0),
             _cell('900 950', top=140.0)],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_orphan_between_complete, ['2011-12', '2012-13'])
        self.assertEqual(
            rows,
            [
                ('Goa', ['512', '612']),
                ('Kerala', ['900', '950']),
            ],
        )
        self.assertEqual(unparsed, [('Orphan State', '')])

        # 5. Orphan leading line before a complete first row stays unparsed,
        #    while a tightly wrapped leading line attaches normally.
        split_orphan_leading = [
            [
                _cell('TABLE 30:', top=10.0, height=8.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0, height=8.0)
            ],
            [
                _cell('State/Union Territory', top=25.0, height=8.0),
                _cell('', top=25.0, height=8.0)
            ],
            [
                _cell('', top=40.0, height=8.0),
                _cell('2011-12 2012-13', top=40.0, height=8.0)
            ],
            [
                _cell('Orphan State', top=100.0, height=8.0),
                _cell('', top=100.0, height=8.0)
            ],
            [
                _cell('Andhra Pradesh', top=125.0, height=8.0),
                _cell('100 200', top=125.0, height=8.0)
            ],
            [
                _cell('Bihar', top=145.0, height=8.0),
                _cell('300 400', top=145.0, height=8.0)
            ],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_orphan_leading, ['2011-12', '2012-13'])
        self.assertEqual(
            rows,
            [
                ('Andhra Pradesh', ['100', '200']),
                ('Bihar', ['300', '400']),
            ],
        )
        self.assertEqual(unparsed, [('Orphan State', '')])

        split_wrapped_leading = [
            [
                _cell('TABLE 30:', top=10.0, height=8.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0, height=8.0)
            ],
            [
                _cell('State/Union Territory', top=25.0, height=8.0),
                _cell('', top=25.0, height=8.0)
            ],
            [
                _cell('', top=40.0, height=8.0),
                _cell('2011-12 2012-13', top=40.0, height=8.0)
            ],
            [
                _cell('Jammu &', top=100.0, height=8.0),
                _cell('', top=100.0, height=8.0)
            ],
            [
                _cell('Kashmir', top=109.0, height=8.0),
                _cell('100 200', top=109.0, height=8.0)
            ],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_wrapped_leading, ['2011-12', '2012-13'])
        self.assertEqual(unparsed, [])
        self.assertEqual(rows, [('Jammu & Kashmir', ['100', '200'])])

        # 6. Distant leading and trailing orphan lines adjacent to wrapped
        #    first/last rows (empty left on value line) route to unparsed.
        split_distant_orphans_around_wrapped = [
            [
                _cell('TABLE 30:', top=10.0, height=8.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0, height=8.0)
            ],
            [
                _cell('State/Union Territory', top=20.0, height=8.0),
                _cell('', top=20.0, height=8.0)
            ],
            [
                _cell('', top=30.0, height=8.0),
                _cell('2011-12 2012-13', top=30.0, height=8.0)
            ],
            [
                _cell('Distant Leading Orphan', top=50.0, height=8.0),
                _cell('', top=50.0, height=8.0)
            ],
            [
                _cell('Andaman & Nicobar', top=100.0, height=8.0),
                _cell('', top=100.0, height=8.0)
            ],
            [
                _cell('', top=105.0, height=8.0),
                _cell('26,565 27,265', top=105.0, height=8.0)
            ],
            [
                _cell('Islands', top=110.0, height=8.0),
                _cell('', top=110.0, height=8.0)
            ],
            [
                _cell('Distant Trailing Orphan', top=160.0, height=8.0),
                _cell('', top=160.0, height=8.0)
            ],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_distant_orphans_around_wrapped, ['2011-12', '2012-13'])
        self.assertEqual(rows,
                         [('Andaman & Nicobar Islands', ['26,565', '27,265'])])
        self.assertEqual(
            unparsed,
            [
                ('Distant Leading Orphan', ''),
                ('Distant Trailing Orphan', ''),
            ],
        )

        # 7. Distant mid-table orphan after a close continuation line on a
        #    wrapped row, and distant mid-table orphan before a close prefix
        #    line on a wrapped row, both route to unparsed.
        split_mid_orphan_after_wrapped = [
            [
                _cell('TABLE 30:', top=10.0, height=8.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0, height=8.0)
            ],
            [
                _cell('State/Union Territory', top=20.0, height=8.0),
                _cell('', top=20.0, height=8.0)
            ],
            [
                _cell('', top=30.0, height=8.0),
                _cell('2011-12 2012-13', top=30.0, height=8.0)
            ],
            [
                _cell('Andaman & Nicobar', top=100.0, height=8.0),
                _cell('', top=100.0, height=8.0)
            ],
            [
                _cell('', top=105.0, height=8.0),
                _cell('26,565 27,265', top=105.0, height=8.0)
            ],
            [
                _cell('Islands', top=110.0, height=8.0),
                _cell('', top=110.0, height=8.0)
            ],
            [
                _cell('Mid Table Banner', top=140.0, height=8.0),
                _cell('', top=140.0, height=8.0)
            ],
            [
                _cell('Goa', top=170.0, height=8.0),
                _cell('512 612', top=170.0, height=8.0)
            ],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_mid_orphan_after_wrapped, ['2011-12', '2012-13'])
        self.assertEqual(
            rows,
            [
                ('Andaman & Nicobar Islands', ['26,565', '27,265']),
                ('Goa', ['512', '612']),
            ],
        )
        self.assertEqual(unparsed, [('Mid Table Banner', '')])

        split_mid_orphan_before_wrapped = [
            [
                _cell('TABLE 30:', top=10.0, height=8.0),
                _cell('GROSS STATE VALUE ADDED', top=10.0, height=8.0)
            ],
            [
                _cell('State/Union Territory', top=20.0, height=8.0),
                _cell('', top=20.0, height=8.0)
            ],
            [
                _cell('', top=30.0, height=8.0),
                _cell('2011-12 2012-13', top=30.0, height=8.0)
            ],
            [
                _cell('Goa', top=100.0, height=8.0),
                _cell('512 612', top=100.0, height=8.0)
            ],
            [
                _cell('Mid Table Banner', top=135.0, height=8.0),
                _cell('', top=135.0, height=8.0)
            ],
            [
                _cell('Jammu &', top=170.0, height=8.0),
                _cell('', top=170.0, height=8.0)
            ],
            [
                _cell('', top=175.0, height=8.0),
                _cell('100 200', top=175.0, height=8.0)
            ],
            [
                _cell('Kashmir', top=180.0, height=8.0),
                _cell('', top=180.0, height=8.0)
            ],
        ]
        rows, unparsed = rbi_sdp_preprocess.parse_split_body_rows(
            split_mid_orphan_before_wrapped, ['2011-12', '2012-13'])
        self.assertEqual(
            rows,
            [
                ('Goa', ['512', '612']),
                ('Jammu & Kashmir', ['100', '200']),
            ],
        )
        self.assertEqual(unparsed, [('Mid Table Banner', '')])

    def test_preprocess_state_tables_passthrough_and_missing_inputs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, 'config.json')
            src_dir = os.path.join(tmpdir, 'source_files')
            out_dir = os.path.join(tmpdir, 'processed_files')
            os.makedirs(src_dir, exist_ok=True)
            os.makedirs(out_dir, exist_ok=True)
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump({'download_dir': src_dir}, f)

            # Stale .xlsx in output_dir must NOT mask an empty input_dir.
            stale_out = os.path.join(out_dir, 'stale.xlsx')
            with open(stale_out, 'wb') as f:
                f.write(_make_valid_xlsx_bytes())
            with self.assertRaisesRegex(RuntimeError, 'Neither Handbook PDF'):
                rbi_sdp_preprocess.preprocess_state_tables(
                    config_path=cfg_path,
                    input_dir_override=src_dir,
                    output_dir_override=out_dir,
                )

            # Direct .xlsx files without a PDF pass through unchanged when
            # input_dir == output_dir.
            direct_xlsx = os.path.join(src_dir, 'Table 19.xlsx')
            with open(direct_xlsx, 'wb') as f:
                f.write(_make_valid_xlsx_bytes())
            result = rbi_sdp_preprocess.preprocess_state_tables(
                config_path=cfg_path,
                input_dir_override=src_dir,
                output_dir_override=src_dir,
            )
            self.assertEqual(result, [direct_xlsx])

            # When output_dir differs from input_dir, direct .xlsx files are
            # staged atomically into output_dir and stale files are removed.
            published = rbi_sdp_preprocess.preprocess_state_tables(
                config_path=cfg_path,
                input_dir_override=src_dir,
                output_dir_override=out_dir,
            )
            expected_out = os.path.join(out_dir, 'Table 19.xlsx')
            self.assertEqual(published, [expected_out])
            self.assertTrue(os.path.exists(expected_out))
            self.assertFalse(os.path.exists(stale_out))


if __name__ == '__main__':
    unittest.main()
