#!/usr/bin/env python3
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
"""Unit and integration tests for Argentina_Census download and processing."""

import io
import os
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

import openpyxl
import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

try:
    from statvar_imports.argentina_census import download
except ModuleNotFoundError:
    import download


class DownloadTest(unittest.TestCase):
    """Tests for helper functions and dataset extraction in download.py."""

    def test_normalize_age_label(self):
        self.assertEqual(download.normalize_age_label('Total'), 'Total')
        self.assertEqual(download.normalize_age_label('0 - 4'), '0-4')
        self.assertEqual(download.normalize_age_label(15.0), '15')
        self.assertEqual(download.normalize_age_label('85 y mas'), '85 y más')
        self.assertEqual(download.normalize_age_label('100 y mas'), '100 y más')

    def test_fmt_num(self):
        self.assertEqual(download.fmt_num(27947446.0), '27947446')
        self.assertEqual(download.fmt_num('13,3'), '13.3')
        self.assertEqual(download.fmt_num('///'), '')
        self.assertEqual(download.fmt_num(None), '')

    def test_parse_age_sex_2022_xlsx(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Cuadro 4'
        ws.append(['Edad', 'Total', 'Mujer', 'Varón'])
        ws.append(['Total', 45892285, 23705494, 22186791])
        ws.append(['0-4', 2989885, 1468541, 1521344])
        buf = io.BytesIO()
        wb.save(buf)

        rows = download.parse_age_sex_2022_xlsx(buf.getvalue())
        self.assertEqual(
            rows,
            [
                ('Total', '45892285', '22186791', '23705494'),
                ('0-4', '2989885', '1521344', '1468541'),
            ],
        )

    def test_parse_age_sex_sheet_xls_and_1991_fix(self):
        fake_rows = [
            ('Total', 32615528, 15937180, 16678348),
            ('70-74', 838000, 355000, 483000),
            ('wrong_label_0', 190000, 82000, 108000),
            ('wrong_label_1', 175000, 75000, 100000),
            ('wrong_label_2', 165000, 70000, 95000),
            ('wrong_label_3', 158000, 66000, 92000),
            ('wrong_label_4', 150000, 62000, 88000),
        ]
        mock_sheet = mock.MagicMock()
        mock_sheet.nrows = len(fake_rows)
        mock_sheet.ncols = 4
        mock_sheet.cell_value.side_effect = lambda r, c: fake_rows[r][c]
        mock_wb = mock.MagicMock()
        mock_wb.sheet_by_index.return_value = mock_sheet

        with mock.patch.object(download.xlrd,
                               'open_workbook',
                               return_value=mock_wb):
            rows = download.parse_age_sex_sheet_xls(b'FAKE_XLS',
                                                    fix_1991_70_74=True)
            self.assertEqual(
                rows,
                [
                    ('Total', '32615528', '15937180', '16678348'),
                    ('70-74', '838000', '355000', '483000'),
                    ('70', '190000', '82000', '108000'),
                    ('71', '175000', '75000', '100000'),
                    ('72', '165000', '70000', '95000'),
                    ('73', '158000', '66000', '92000'),
                    ('74', '150000', '62000', '88000'),
                ],
            )

            mock_sheet.ncols = 0
            self.assertEqual(download.parse_age_sex_sheet_xls(b'EMPTY_XLS'), [])

    def test_extract_xls_from_zip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('nested/c80b_totalpaís_g2.xls', b'XLS_CONTENT_1980')
        zip_bytes = buf.getvalue()

        self.assertEqual(
            download.extract_xls_from_zip(zip_bytes, 'c80b_totalpais_g2.xls'),
            b'XLS_CONTENT_1980',
        )
        with self.assertRaises(KeyError):
            download.extract_xls_from_zip(zip_bytes, 'missing_file.xls')

    def test_write_csv_atomically(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_csv = os.path.join(tmp_dir, 'sample.csv')
            download._write_csv_atomically(out_csv, ['Year', 'Val'],
                                           [(2022, '100')])
            self.assertTrue(os.path.exists(out_csv))
            with open(out_csv, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read().splitlines(),
                                 ['Year,Val', '2022,100'])

            with self.assertRaises(RuntimeError):
                download._write_csv_atomically(out_csv, ['Year', 'Val'], [])

    def test_collect_required_urls_uses_https_indec(self):
        test_im_url = (
            'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2026.xlsx')
        urls = download.collect_required_urls(infant_mortality_url=test_im_url)
        self.assertGreater(len(urls), 150)
        self.assertIn(test_im_url, urls)
        for url in urls:
            self.assertTrue(
                url.startswith('https://www.indec.gob.ar/ftp/'),
                f'Unexpected URL domain: {url}',
            )

    @mock.patch('requests.get')
    def test_resolve_infant_mortality_url_from_index_html(self, mock_get):
        sample_html = (
            '<a href="/ftp/cuadros/sociedad/010506_2025.xlsx">2025</a>'
            '<a href="/ftp/cuadros/sociedad/010506_2026.xlsx">2026</a>')
        mock_response = mock.MagicMock()
        mock_response.status_code = 200
        mock_response.text = sample_html
        mock_get.return_value = mock_response
        self.assertEqual(
            download.resolve_infant_mortality_url(retries=1, retry_secs=0),
            'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2026.xlsx',
        )

    @mock.patch('requests.get')
    def test_resolve_infant_mortality_url_fallback_skips_soft_404(
            self, mock_get):
        url_2027 = (
            'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2027.xlsx')
        url_2026 = (
            'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2026.xlsx')

        def side_effect(url, **_kwargs):
            mock_resp = mock.MagicMock()
            if url == download.SALUD_INDEX_URL:
                mock_resp.status_code = 200
                mock_resp.text = '<html>No table links</html>'
            elif url == url_2027:
                mock_resp.status_code = 200
                mock_resp.content = b'<!DOCTYPE html><html>Soft 404</html>'
            elif url == url_2026:
                mock_resp.status_code = 200
                mock_resp.content = b'PK\x03\x04FAKE_XLSX_2026'
            else:
                mock_resp.status_code = 404
            return mock_resp

        mock_get.side_effect = side_effect
        self.assertEqual(
            download.resolve_infant_mortality_url(current_year=2026,
                                                  min_year=2025,
                                                  retries=1,
                                                  retry_secs=0),
            url_2026,
        )

    @mock.patch('requests.get')
    def test_resolve_infant_mortality_url_fallback_on_index_404(self, mock_get):
        url_2026 = (
            'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2026.xlsx')

        def side_effect(url, **_kwargs):
            mock_resp = mock.MagicMock()
            if url == url_2026:
                mock_resp.status_code = 200
                mock_resp.content = b'PK\x03\x04FAKE_XLSX_2026'
            else:
                mock_resp.status_code = 404
            return mock_resp

        mock_get.side_effect = side_effect
        self.assertEqual(
            download.resolve_infant_mortality_url(current_year=2026,
                                                  min_year=2025,
                                                  retries=1,
                                                  retry_secs=0),
            url_2026,
        )

    @mock.patch('requests.get')
    def test_resolve_infant_mortality_url_propagates_index_server_error(
            self, mock_get):
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 503
        mock_resp.raise_for_status.side_effect = requests.HTTPError(
            '503 Server Error', response=mock_resp)
        mock_get.return_value = mock_resp
        with self.assertRaises(RuntimeError):
            download.resolve_infant_mortality_url(current_year=2026,
                                                  min_year=2025,
                                                  retries=1,
                                                  retry_secs=0)
        # Must fail fast instead of falling back to year probing.
        self.assertEqual(mock_get.call_count, 1)

    @mock.patch('requests.get')
    def test_resolve_infant_mortality_url_propagates_probe_network_error(
            self, mock_get):
        url_2026 = (
            'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2026.xlsx')
        url_2025 = (
            'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2025.xlsx')

        def side_effect(url, **_kwargs):
            if url == download.SALUD_INDEX_URL:
                resp = mock.MagicMock()
                resp.status_code = 404
                return resp
            if url == url_2026:
                raise requests.ConnectionError('transient timeout')
            if url == url_2025:
                resp = mock.MagicMock()
                resp.status_code = 200
                resp.content = b'PK\x03\x04FAKE_XLSX_2025'
                return resp
            resp = mock.MagicMock()
            resp.status_code = 404
            return resp

        mock_get.side_effect = side_effect
        with self.assertRaises(RuntimeError):
            download.resolve_infant_mortality_url(current_year=2025,
                                                  min_year=2025,
                                                  retries=1,
                                                  retry_secs=0)

    @mock.patch('requests.get')
    def test_resolve_infant_mortality_url_raises_when_none_found(
            self, mock_get):
        mock_resp = mock.MagicMock()
        mock_resp.status_code = 404
        mock_get.return_value = mock_resp
        with self.assertRaises(RuntimeError):
            download.resolve_infant_mortality_url(current_year=2025,
                                                  min_year=2025,
                                                  retries=1,
                                                  retry_secs=0)

    def test_parse_infant_mortality_xlsx_rejects_legacy_xls(self):
        with self.assertRaises(ValueError):
            download.parse_infant_mortality_xlsx(
                b'LEGACY_XLS',
                'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2025.xls',
            )

    def test_parse_infant_mortality_xlsx_dynamic_years(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(['Jurisdicción', 2020, 2021, 2022, 2023, '2024*'])
        for idx, j in enumerate(download.JURISDICTIONS):
            ws.append([j[0], 8.0 + idx * 0.1, 8.1, 8.2, 8.3, 8.4])
        buf = io.BytesIO()
        wb.save(buf)

        rows = download.parse_infant_mortality_xlsx(
            buf.getvalue(),
            'https://www.indec.gob.ar/ftp/cuadros/sociedad/010506_2026.xlsx',
        )
        self.assertEqual(len(rows), len(download.JURISDICTIONS) * 5)
        self.assertIn(('2024', 'Total del país', '8.4'), rows)

    def test_parse_year_header(self):
        self.assertEqual(download._parse_year_header(2024.0), '2024')
        self.assertEqual(download._parse_year_header('2025'), '2025')
        self.assertEqual(download._parse_year_header('2024*'), '2024')
        self.assertEqual(download._parse_year_header('2024 (1)'), '2024')
        self.assertIsNone(download._parse_year_header('1999'))
        self.assertIsNone(download._parse_year_header('Jurisdicción'))

    def test_fetch_url_with_download_util(self):
        test_url = 'https://www.indec.gob.ar/ftp/test_payload.xls'
        download.download_util.set_test_url_download_response(
            test_url, {}, b'FAKE_XLS_BYTES')
        self.assertEqual(download.fetch_url(test_url), b'FAKE_XLS_BYTES')

        with tempfile.TemporaryDirectory() as tmp_dir:
            results = download.fetch_all_urls([test_url],
                                              max_workers=1,
                                              raw_dir=tmp_dir)
            self.assertEqual(results[test_url], b'FAKE_XLS_BYTES')
            raw_file = os.path.join(tmp_dir, 'test_payload.xls')
            self.assertTrue(os.path.exists(raw_file))
            with open(raw_file, 'rb') as f:
                self.assertEqual(f.read(), b'FAKE_XLS_BYTES')

        html_url = 'https://www.indec.gob.ar/ftp/error.xls'
        download.download_util.set_test_url_download_response(
            html_url, {}, b'<!DOCTYPE html><html>Error</html>')
        with self.assertRaises(RuntimeError):
            download.fetch_url(html_url)

    def test_aa2_2022_aliases_resolve_to_known_places(self):
        places_csv = os.path.join(_MODULE_DIR, 'argentina_places_resolved.csv')
        with open(places_csv, 'r', encoding='utf-8') as f:
            resolved_names = {
                line.split(',', 1)[0].strip().strip('"')
                for line in f.read().splitlines()[1:]
                if line.strip()
            }
        for alias_key, canonical_key in download.AA2_2022_ALIASES.items():
            self.assertNotIn(alias_key, resolved_names)
            self.assertIn(canonical_key, resolved_names)

    def test_build_datasets_raises_on_empty_sheet(self):
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, 'w') as zf:
            zf.writestr('c80b_totalpaís_g2.xls', b'EMPTY_XLS')

        with tempfile.TemporaryDirectory() as tmp_dir, \
             mock.patch.object(download, 'parse_age_sex_sheet_xls', return_value=[]):
            with self.assertRaises(RuntimeError):
                download.build_datasets(
                    {
                        f'{download.POBLACION_FTP_URL}/pv_80_totalpais.zip':
                            zip_buf.getvalue()
                    },
                    tmp_dir,
                )


if __name__ == '__main__':
    unittest.main()
