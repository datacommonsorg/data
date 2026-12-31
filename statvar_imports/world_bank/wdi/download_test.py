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
"""Unit tests for World Bank WDI raw download script."""

import io
import os
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

import pandas as pd
import requests

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_MODULE_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)

from statvar_imports.world_bank.wdi import download

_CSV_PREAMBLE = (
    '"Data Source","World Development Indicators",\n'
    '\n'
    '"Last Updated Date","2026-12-16",\n'
    '\n'
    '"Country Name","Country Code","Indicator Name","Indicator Code","2020",\n')
_SAMPLE_XLS_PATH = os.path.join(_MODULE_DIR, 'test_data', 'wdi_xls_input.xlsx')


def _make_zip(member_name: str, content: str | bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr(member_name, content)
    return buf.getvalue()


def _make_response(status_code: int = 200,
                   content: bytes = b'',
                   headers: dict | None = None) -> mock.Mock:
    resp = mock.Mock(status_code=status_code,
                     content=content,
                     headers=headers or {})
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(
            f'HTTP {status_code}')
    else:
        resp.raise_for_status.return_value = None
    return resp


class WdiDownloadTest(unittest.TestCase):

    def setUp(self) -> None:
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.configured = {'SP.POP.TOTL'}

    def test_download_country_saves_raw_csv_unchanged(self) -> None:
        raw_csv = (
            _CSV_PREAMBLE +
            '"Afghanistan","AFG","Population, total","SP.POP.TOTL","38972230",\n'
        )
        zip_bytes = _make_zip('API_AFG_DS2_EN_csv_v2_13473.CSV', raw_csv)
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _make_response(200, zip_bytes)

        fmt, saved_path = download.download_country(
            session=session,
            iso3166alpha3='AFG',
            output_dir=self.temp_dir.name,
            configured_indicators=self.configured,
            retry_delay=0,
        )

        self.assertEqual(fmt, 'csv')
        # Uppercase .CSV extension is normalized to .csv to match run.sh globs.
        self.assertEqual(os.path.basename(saved_path),
                         'API_AFG_DS2_EN_csv_v2_13473.csv')
        self.assertEqual(os.path.basename(os.path.dirname(saved_path)), 'csv')
        with open(saved_path, 'rb') as f:
            self.assertEqual(f.read(), raw_csv.encode('utf-8'))
        session.get.assert_called_once_with(
            'http://api.worldbank.org/v2/en/country/AFG?downloadformat=csv',
            timeout=60)

    def test_download_country_real_excel_workbook_fallback(self) -> None:
        zip_bytes = _make_zip(
            'API_CMR_DS6_en_csv_v2_47728.csv',
            _CSV_PREAMBLE + '"Cameroon","CMR","Debt","DT.DOD.DECT.CD","100",\n')
        with open(_SAMPLE_XLS_PATH, 'rb') as f:
            real_xlsx_bytes = f.read()
        csv_resp = _make_response(200, zip_bytes)
        excel_resp = _make_response(
            200,
            real_xlsx_bytes,
            headers={
                'Content-Disposition':
                    'attachment; Filename="API_CMR_DS2_en_excel_v2_19358.XLSX"'
            },
        )
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [csv_resp, excel_resp]

        fmt, saved_path = download.download_country(
            session=session,
            iso3166alpha3='CMR',
            output_dir=self.temp_dir.name,
            configured_indicators=self.configured,
            retry_delay=0,
        )

        self.assertEqual(fmt, 'xls')
        self.assertEqual(os.path.basename(saved_path),
                         'API_CMR_DS2_en_excel_v2_19358.xlsx')
        self.assertEqual(os.path.basename(os.path.dirname(saved_path)), 'xls')
        with open(saved_path, 'rb') as f:
            self.assertEqual(f.read(), real_xlsx_bytes)
        self.assertEqual(session.get.call_count, 2)
        self.assertIn('downloadformat=excel',
                      session.get.call_args_list[1].args[0])

    @mock.patch.object(download.pd, 'read_excel')
    def test_download_country_falls_back_to_excel_on_empty_ds2_csv(
            self, mock_read_excel) -> None:
        zip_bytes = _make_zip('API_CMR_DS2_en_csv_v2_12345.csv', _CSV_PREAMBLE)
        csv_resp = _make_response(200, zip_bytes)
        excel_resp = _make_response(
            200,
            b'fake-xls-bytes',
            headers={
                'Content-Disposition':
                    'attachment; filename=API_CMR_DS2_en_excel_v2_19358.xls'
            },
        )
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [csv_resp, excel_resp]
        mock_read_excel.return_value = pd.DataFrame({
            'Country Name': ['Cameroon'],
            'Country Code': ['CMR'],
            'Indicator Name': ['Population, total'],
            'Indicator Code': ['SP.POP.TOTL'],
            '2020': [26500000.0],
        })

        fmt, saved_path = download.download_country(
            session=session,
            iso3166alpha3='CMR',
            output_dir=self.temp_dir.name,
            configured_indicators=self.configured,
            retry_delay=0,
        )

        self.assertEqual(fmt, 'xls')
        self.assertTrue(os.path.exists(saved_path))

    @mock.patch.object(download.pd, 'read_excel')
    def test_download_country_falls_back_to_excel_on_all_blank_ds2_csv(
            self, mock_read_excel) -> None:
        zip_bytes = _make_zip(
            'API_CMR_DS2_en_csv_v2_12345.csv', _CSV_PREAMBLE +
            '"Cameroon","CMR","Population, total","SP.POP.TOTL","",\n')
        csv_resp = _make_response(200, zip_bytes)
        excel_resp = _make_response(
            200,
            b'fake-xls-bytes',
            headers={
                'Content-Disposition':
                    'attachment; filename=API_CMR_DS2_en_excel_v2_19358.xls'
            },
        )
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [csv_resp, excel_resp]
        mock_read_excel.return_value = pd.DataFrame({
            'Country Name': ['Cameroon'],
            'Country Code': ['CMR'],
            'Indicator Name': ['Population, total'],
            'Indicator Code': ['SP.POP.TOTL'],
            '2020': [26500000.0],
        })

        fmt, _ = download.download_country(
            session=session,
            iso3166alpha3='CMR',
            output_dir=self.temp_dir.name,
            configured_indicators=self.configured,
            retry_delay=0,
        )
        self.assertEqual(fmt, 'xls')

    def test_download_country_retries_408_429_503_and_network_error(
            self) -> None:
        raw_csv = (
            _CSV_PREAMBLE +
            '"Afghanistan","AFG","Population, total","SP.POP.TOTL","100",\n')
        zip_bytes = _make_zip('API_AFG_DS2_EN_csv_v2_1.csv', raw_csv)
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            requests.ConnectionError('reset by peer'),
            _make_response(408, b'timeout'),
            _make_response(429, b'rate limited'),
            _make_response(503, b'busy'),
            _make_response(200, zip_bytes),
        ]

        with mock.patch.object(download.log_util, 'log_struct') as mock_log:
            fmt, _ = download.download_country(
                session=session,
                iso3166alpha3='AFG',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                max_retries=5,
                retry_delay=0,
            )

        self.assertEqual(fmt, 'csv')
        self.assertEqual(session.get.call_count, 5)
        self.assertEqual(mock_log.call_count, 5)
        # First call logged the ConnectionError before retrying.
        self.assertEqual(mock_log.call_args_list[0].args[0], 'WARNING')
        self.assertIsNone(mock_log.call_args_list[0].args[2]['http_status'])

    def test_download_country_does_not_retry_permanent_404(self) -> None:
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _make_response(404, b'not found')

        with self.assertRaisesRegex(RuntimeError, r'AFG.*404'):
            download.download_country(
                session=session,
                iso3166alpha3='AFG',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                max_retries=3,
                retry_delay=0,
            )
        self.assertEqual(session.get.call_count, 1)

    def test_download_country_raises_on_excel_fallback_http_error(self) -> None:
        zip_bytes = _make_zip(
            'API_CMR_DS6_en_csv_v2_47728.csv',
            _CSV_PREAMBLE + '"Cameroon","CMR","Debt","DT.DOD.DECT.CD","100",\n')
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(200, zip_bytes),
            _make_response(500, b'error'),
            _make_response(500, b'error'),
        ]

        with self.assertRaisesRegex(
                RuntimeError, r'CMR.*downloadformat=excel.*500.*row_count=0'):
            download.download_country(
                session=session,
                iso3166alpha3='CMR',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                max_retries=2,
                retry_delay=0,
            )

    def test_download_country_raises_on_non_ds2_excel_case_insensitive(
            self) -> None:
        zip_bytes = _make_zip(
            'API_CMR_DS6_en_csv_v2_47728.csv',
            _CSV_PREAMBLE + '"Cameroon","CMR","Debt","DT.DOD.DECT.CD","100",\n')
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(200, zip_bytes),
            _make_response(
                200,
                b'fake-xls',
                headers={
                    'Content-Disposition':
                        'attachment; Filename=API_CMR_DS6_en_excel_v2_47728.xls'
                }),
        ]

        with self.assertRaisesRegex(RuntimeError,
                                    r'Non-WDI Excel.*CMR.*DS6.*row_count=0'):
            download.download_country(
                session=session,
                iso3166alpha3='CMR',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                retry_delay=0,
            )

    def test_download_country_raises_on_corrupt_excel_soft_404(self) -> None:
        zip_bytes = _make_zip(
            'API_CMR_DS6_en_csv_v2_47728.csv',
            _CSV_PREAMBLE + '"Cameroon","CMR","Debt","DT.DOD.DECT.CD","100",\n')
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(200, zip_bytes),
            _make_response(
                200,
                b'<html>Temporarily Unavailable</html>',
                headers={
                    'Content-Disposition':
                        'attachment; filename=API_CMR_DS2_en_excel_v2_19358.xls'
                }),
        ]

        with self.assertRaisesRegex(
                RuntimeError,
                r'Invalid Excel fallback.*CMR.*downloadformat=excel.*200.*Temporarily Unavailable'
        ):
            download.download_country(
                session=session,
                iso3166alpha3='CMR',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                retry_delay=0,
            )

    @mock.patch.object(download.pd, 'read_excel')
    def test_download_country_raises_on_zero_observations_after_fallback(
            self, mock_read_excel) -> None:
        zip_bytes = _make_zip(
            'API_CMR_DS6_en_csv_v2_47728.csv',
            _CSV_PREAMBLE + '"Cameroon","CMR","Debt","DT.DOD.DECT.CD","100",\n')
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(200, zip_bytes),
            _make_response(
                200,
                b'fake-xls',
                headers={
                    'Content-Disposition':
                        'attachment; filename=API_CMR_DS2_en_excel_v2_19358.xls'
                }),
        ]
        mock_read_excel.return_value = pd.DataFrame({
            'Country Name': ['Cameroon'],
            'Country Code': ['CMR'],
            'Indicator Name': ['Population, total'],
            'Indicator Code': ['SP.POP.TOTL'],
            '2020': [''],
        })

        with self.assertRaisesRegex(
                RuntimeError, r'CMR.*downloadformat=excel.*200.*row_count=0'):
            download.download_country(
                session=session,
                iso3166alpha3='CMR',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                retry_delay=0,
            )

    def test_download_country_raises_on_zero_matched_indicators_excel(
            self) -> None:
        zip_bytes = _make_zip(
            'API_CMR_DS6_en_csv_v2_47728.csv',
            _CSV_PREAMBLE + '"Cameroon","CMR","Debt","DT.DOD.DECT.CD","100",\n')
        with open(_SAMPLE_XLS_PATH, 'rb') as f:
            real_xlsx_bytes = f.read()
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _make_response(200, zip_bytes),
            _make_response(
                200,
                real_xlsx_bytes,
                headers={
                    'Content-Disposition':
                        'attachment; filename=API_CMR_DS2_en_excel_v2_19358.xlsx'
                }),
        ]

        with self.assertRaisesRegex(
                RuntimeError,
                r'No configured WDI indicators.*CMR.*Excel fallback.*0 of 1'):
            download.download_country(
                session=session,
                iso3166alpha3='CMR',
                output_dir=self.temp_dir.name,
                configured_indicators={'NON.EXISTENT.CODE'},
                retry_delay=0,
            )

    def test_download_country_raises_on_zero_matched_indicators(self) -> None:
        raw_csv = (_CSV_PREAMBLE +
                   '"Cameroon","CMR","Debt","DT.DOD.DECT.CD","100",\n')
        zip_bytes = _make_zip('API_CMR_DS2_EN_csv_v2_1.csv', raw_csv)
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _make_response(200, zip_bytes)

        with self.assertRaisesRegex(
                RuntimeError, r'No configured WDI indicators.*CMR.*0 of 1'):
            download.download_country(
                session=session,
                iso3166alpha3='CMR',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                retry_delay=0,
            )

    def test_download_country_raises_on_non_zip_soft_404(self) -> None:
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _make_response(200,
                                                  b'<html>Not Found</html>')

        with self.assertRaisesRegex(RuntimeError, r'Invalid ZIP.*AFG.*200'):
            download.download_country(
                session=session,
                iso3166alpha3='AFG',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                retry_delay=0,
            )

    def test_download_country_raises_on_invalid_utf8_csv(self) -> None:
        zip_bytes = _make_zip('API_AFG_DS2_EN_csv_v2_1.csv', b'\xff\xfe\xfd')
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _make_response(200, zip_bytes)

        with self.assertRaisesRegex(RuntimeError,
                                    r'Invalid CSV payload.*AFG.*200'):
            download.download_country(
                session=session,
                iso3166alpha3='AFG',
                output_dir=self.temp_dir.name,
                configured_indicators=self.configured,
                retry_delay=0,
            )

    def test_is_numeric_rejects_non_finite_values(self) -> None:
        self.assertTrue(download._is_numeric('123.45'))
        self.assertTrue(download._is_numeric('-1e5'))
        self.assertFalse(download._is_numeric('inf'))
        self.assertFalse(download._is_numeric('-inf'))
        self.assertFalse(download._is_numeric('nan'))
        self.assertFalse(download._is_numeric(''))
        self.assertFalse(download._is_numeric(None))

    def test_inspect_csv_bytes_handles_reordered_columns(self) -> None:
        reordered = (
            '"Data Source","World Development Indicators",\n'
            '\n'
            '"Last Updated Date","2026-12-16",\n'
            '\n'
            '"2020","Indicator Code","Country Code","Country Name","Indicator Name",\n'
            '"38972230","SP.POP.TOTL","AFG","Afghanistan","Population, total",\n'
            '"inf","SP.POP.TOTL","AFG","Afghanistan","Population, total",\n')
        numeric_obs, matched = download._inspect_csv_bytes(
            reordered.encode('utf-8'), {'SP.POP.TOTL'})
        self.assertEqual(numeric_obs, 1)
        self.assertEqual(matched, {'SP.POP.TOTL'})

    def test_extract_content_disposition_filename_sanitization(self) -> None:
        fallback = 'API_CMR_DS2_en_excel_v2.xls'
        self.assertEqual(
            download._extract_content_disposition_filename(
                {
                    'Content-Disposition':
                        'attachment; filename="API_CMR_DS2.XLS"'
                }, fallback),
            'API_CMR_DS2.xls',
        )
        self.assertEqual(
            download._extract_content_disposition_filename(
                {
                    'Content-Disposition':
                        r'attachment; filename=C:\dir\API_CMR_DS2.XLSX'
                }, fallback),
            'API_CMR_DS2.xlsx',
        )
        for bad_header in (
                'attachment; filename=..',
                'attachment; filename=.',
                'attachment; filename=API_CMR,DS2.xls',
                'attachment; filename=API_CMR_DS2.txt',
                'attachment; filename=.xls',
                '',
        ):
            self.assertEqual(
                download._extract_content_disposition_filename(
                    {'Content-Disposition': bad_header}, fallback),
                fallback,
            )

    def test_is_wdi_csv_member_requires_api_prefix_ds2_and_csv(self) -> None:
        self.assertTrue(
            download._is_wdi_csv_member('API_AFG_DS2_en_csv_v2_1.csv'))
        self.assertTrue(
            download._is_wdi_csv_member('sub/API_AFG_DS2_en_csv_v2_1.CSV'))
        self.assertFalse(
            download._is_wdi_csv_member('Metadata_Indicator_API_AFG_DS2.csv'))
        self.assertFalse(
            download._is_wdi_csv_member('API_AFG_DS2_en_csv_v2_1.txt'))
        self.assertFalse(
            download._is_wdi_csv_member('API_AFG_DS6_en_csv_v2_1.csv'))

    def test_load_country_codes_and_configured_indicators(self) -> None:
        countries = download.load_country_codes(
            os.path.join(_MODULE_DIR, 'WorldBankCountries.csv'))
        self.assertEqual(len(countries), 218)
        self.assertIn('USA', countries)
        self.assertEqual(
            download.load_country_codes('unused.csv', subset_csv='USA, CMR '),
            ['USA', 'CMR'])
        with self.assertRaises(ValueError):
            download.load_country_codes('unused.csv', subset_csv=' , ')

        indicators = download.load_configured_indicators(
            os.path.join(_MODULE_DIR, 'wdi_pvmap.csv'))
        self.assertEqual(len(indicators), 80)
        self.assertIn('SP.POP.TOTL', indicators)

        empty_pv = os.path.join(self.temp_dir.name, 'empty_pv.csv')
        with open(empty_pv, 'w', encoding='utf-8') as f:
            f.write('key,property,value\n')
        with self.assertRaises(ValueError):
            download.load_configured_indicators(empty_pv)

    def test_download_all_countries_cleans_stale_files_full_and_subset(
            self) -> None:
        csv_dir = os.path.join(self.temp_dir.name, 'csv')
        xls_dir = os.path.join(self.temp_dir.name, 'xls')
        os.makedirs(csv_dir)
        os.makedirs(xls_dir)

        stale_afg = os.path.join(csv_dir, 'API_AFG_DS2_en_csv_v2_old.csv')
        stale_afg_xls = os.path.join(xls_dir, 'API_AFG_DS2_en_excel_old.xls')
        other_usa = os.path.join(csv_dir, 'API_USA_DS2_en_csv_v2_keep.csv')
        for p in (stale_afg, stale_afg_xls, other_usa):
            with open(p, 'w', encoding='utf-8') as f:
                f.write('old')

        raw_afg = (
            _CSV_PREAMBLE +
            '"Afghanistan","AFG","Population, total","SP.POP.TOTL","100",\n')
        afg_zip = _make_zip('API_AFG_DS2_en_csv_v2_new.csv', raw_afg)

        # Subset run replaces AFG's stale files without removing USA.
        with mock.patch.object(download.requests, 'Session') as mock_sess_cls:
            mock_sess = mock_sess_cls.return_value.__enter__.return_value
            mock_sess.get.return_value = _make_response(200, afg_zip)
            saved = download.download_all_countries(
                countries_csv=os.path.join(_MODULE_DIR,
                                           'WorldBankCountries.csv'),
                pv_map_path=os.path.join(_MODULE_DIR, 'wdi_pvmap.csv'),
                output_dir=self.temp_dir.name,
                retry_delay=0,
                subset_csv='AFG',
            )
        self.assertEqual(len(saved['csv']), 1)
        self.assertFalse(os.path.exists(stale_afg))
        self.assertFalse(os.path.exists(stale_afg_xls))
        self.assertTrue(os.path.exists(other_usa))

        # Full run removes any file not produced in that run.
        countries_file = os.path.join(self.temp_dir.name, 'countries.csv')
        with open(countries_file, 'w', encoding='utf-8') as f:
            f.write('ISO3166Alpha3\nAFG\n')
        with mock.patch.object(download.requests, 'Session') as mock_sess_cls:
            mock_sess = mock_sess_cls.return_value.__enter__.return_value
            mock_sess.get.return_value = _make_response(200, afg_zip)
            download.download_all_countries(
                countries_csv=countries_file,
                pv_map_path=os.path.join(_MODULE_DIR, 'wdi_pvmap.csv'),
                output_dir=self.temp_dir.name,
                retry_delay=0,
            )
        self.assertFalse(os.path.exists(other_usa))
        self.assertTrue(
            os.path.exists(
                os.path.join(csv_dir, 'API_AFG_DS2_en_csv_v2_new.csv')))


if __name__ == '__main__':
    unittest.main()
