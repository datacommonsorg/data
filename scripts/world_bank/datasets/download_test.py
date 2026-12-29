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
"""Unit tests for scripts/world_bank/datasets/download.py."""

import io
import json
import os
import tempfile
import unittest
from unittest import mock
import zipfile

import pandas as pd
import requests

from scripts.world_bank.datasets import download

_INVALID_INDICATOR_XML = (b'<?xml version="1.0" encoding="utf-8"?>'
                          b'<wb:error xmlns:wb="http://www.worldbank.org">'
                          b'<wb:message id="120" key="Invalid value">'
                          b'The provided parameter value is not valid'
                          b'</wb:message></wb:error>')

_SAMPLE_WB_CSV = (
    '"Data Source","World Development Indicators",\n'
    '\n'
    '"Last Updated Date","2026-12-16",\n'
    '\n'
    '"Country Name","Country Code","Indicator Name","Indicator Code","1960","2025",\n'
    '"United States","USA","Population ages 65 and above, female","SP.POP.65UP.FE.IN","8809058","33976008",\n'
)


def _make_zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


def _make_excel_bytes(rows: list[list]) -> bytes:
    buf = io.BytesIO()
    df = pd.DataFrame(rows)
    with pd.ExcelWriter(buf, engine='openpyxl') as writer:
        df.to_excel(writer, sheet_name='Data', index=False, header=False)
    return buf.getvalue()


def _mock_response(status_code: int = 200,
                   content: bytes = b'',
                   headers: dict | None = None,
                   json_data=None) -> mock.Mock:
    resp = mock.Mock(spec=requests.Response)
    resp.status_code = status_code
    resp.content = content
    resp.headers = headers or {}
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError('No JSON payload')
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.exceptions.HTTPError(
            f'HTTP {status_code}', response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp


class DownloadTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.output_dir = os.path.join(self.tmp_dir.name, 'input_files')
        os.makedirs(self.output_dir, exist_ok=True)

    @mock.patch.object(download.time, 'sleep')
    def test_download_url_passes_timeout_and_retries_5xx(self, mock_sleep):
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _mock_response(status_code=502, content=b'Bad Gateway'),
            _mock_response(status_code=524, content=b'Timeout'),
            _mock_response(status_code=200, content=b'ok'),
        ]

        resp = download.download_url('https://api.worldbank.org/v2/test',
                                     session=session,
                                     timeout=(5, 15),
                                     max_retries=4,
                                     backoff_base=1.0)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(session.get.call_count, 3)
        for call in session.get.call_args_list:
            self.assertEqual(call.kwargs['timeout'], (5, 15))
        self.assertEqual(mock_sleep.call_count, 2)

    @mock.patch.object(download.time, 'sleep')
    def test_download_url_does_not_retry_permanent_404(self, mock_sleep):
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _mock_response(status_code=404,
                                                  content=b'Not Found')

        with self.assertRaises(requests.exceptions.HTTPError):
            download.download_url('https://api.worldbank.org/v2/missing',
                                  session=session,
                                  max_retries=4)

        self.assertEqual(session.get.call_count, 1)
        mock_sleep.assert_not_called()

    def test_fetch_indicator_sources_paginates_all_pages(self):
        session = mock.Mock(spec=requests.Session)
        page1 = [{
            'page': 1,
            'pages': 2
        }, [{
            'id': 'SP.POP.65UP.FE.IN',
            'source': {
                'id': '2',
                'value': 'WDI'
            }
        }]]
        page2 = [{
            'page': 2,
            'pages': 2
        },
                 [{
                     'id': 'IC.REG.COST.PC.MA.ZS',
                     'source': {
                         'id': '57',
                         'value': 'WDI Archives'
                     }
                 }]]
        session.get.side_effect = [
            _mock_response(200, json_data=page1),
            _mock_response(200, json_data=page2),
        ]

        sources = download.fetch_indicator_sources(session=session)

        self.assertEqual(
            sources,
            {
                'SP.POP.65UP.FE.IN': '2',
                'IC.REG.COST.PC.MA.ZS': '57',
            },
        )
        self.assertEqual(session.get.call_count, 2)

    def test_download_indicator_csv_matching_ds_succeeds(self):
        zip_bytes = _make_zip_bytes({
            'Metadata_Indicator_API_SP.POP.65UP.MA.IN_DS2_en_csv_v2_1.csv':
                b'meta',
            'API_SP.POP.65UP.MA.IN_DS2_en_csv_v2_1.csv':
                _SAMPLE_WB_CSV.encode('utf-8'),
        })
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _mock_response(200, content=zip_bytes)

        status, filename = download.download_indicator('SP.POP.65UP.MA.IN',
                                                       '2',
                                                       self.output_dir,
                                                       session=session)

        self.assertEqual(status, 'downloaded_csv')
        self.assertEqual(filename, 'API_SP.POP.65UP.MA.IN_DS2_en_csv_v2_1.csv')
        saved_path = os.path.join(self.output_dir, filename)
        self.assertTrue(os.path.exists(saved_path))
        with open(saved_path, 'r', encoding='utf-8') as f:
            self.assertEqual(f.read(), _SAMPLE_WB_CSV)

    def test_download_indicator_ds_mismatch_falls_back_to_excel_and_cleans_stale(
            self):
        stale_csv = os.path.join(
            self.output_dir, 'API_SP.POP.65UP.FE.IN_DS40_en_csv_v2_18864.csv')
        with open(stale_csv, 'w', encoding='utf-8') as f:
            f.write('stale')

        wrong_ds_zip = _make_zip_bytes({
            'API_SP.POP.65UP.FE.IN_DS40_en_csv_v2_18864.csv':
                _SAMPLE_WB_CSV.encode('utf-8'),
        })
        excel_bytes = _make_excel_bytes([
            ['Data Source', 'World Development Indicators', None, None, None],
            ['Last Updated Date', '2026-12-16', None, None, None],
            [None, None, None, None, None],
            [
                'Country Name', 'Country Code', 'Indicator Name',
                'Indicator Code', 1960
            ],
            [
                'United States', 'USA', 'Population ages 65 and above, female',
                'SP.POP.65UP.FE.IN', 8809058
            ],
        ])
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _mock_response(200, content=wrong_ds_zip),
            _mock_response(
                200,
                content=excel_bytes,
                headers={
                    'Content-Disposition':
                        'attachment; filename=API_SP.POP.65UP.FE.IN_DS2_en_excel_v2_11289.xlsx'
                },
            ),
        ]

        status, filename = download.download_indicator('SP.POP.65UP.FE.IN',
                                                       '2',
                                                       self.output_dir,
                                                       session=session)

        self.assertEqual(status, 'downloaded_excel_fallback')
        self.assertEqual(filename,
                         'API_SP.POP.65UP.FE.IN_DS2_en_excel_v2_11289.xlsx')
        self.assertTrue(os.path.exists(os.path.join(self.output_dir, filename)))
        self.assertFalse(os.path.exists(stale_csv))
        self.assertIn('downloadformat=excel',
                      session.get.call_args_list[1].args[0])

    def test_download_indicator_ds_mismatch_wrong_excel_ds_raises(self):
        wrong_ds_zip = _make_zip_bytes({
            'API_SP.POP.65UP.FE.IN_DS40_en_csv_v2_18864.csv':
                _SAMPLE_WB_CSV.encode('utf-8'),
        })
        excel_bytes = _make_excel_bytes([
            ['Country Name', 'Country Code', 'Indicator Code', 1960],
            ['United States', 'USA', 'SP.POP.65UP.FE.IN', 8809058],
        ])
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _mock_response(200, content=wrong_ds_zip),
            _mock_response(
                200,
                content=excel_bytes,
                headers={
                    'Content-Disposition':
                        'attachment; filename=API_SP.POP.65UP.FE.IN_DS40_en_excel_v2_999.xlsx'
                },
            ),
        ]

        with self.assertRaisesRegex(RuntimeError, r'DS40.*expected DS2'):
            download.download_indicator('SP.POP.65UP.FE.IN',
                                        '2',
                                        self.output_dir,
                                        session=session,
                                        max_retries=1)

    def test_download_indicator_metadata_only_zip_and_empty_excel_marks_empty_upstream(
            self):
        meta_only_zip = _make_zip_bytes({
            'Metadata_Indicator_API_SH.DTH.OCVD.ZS_DS2_en_csv_v2_28709.csv':
                b'meta',
        })
        empty_excel = _make_excel_bytes([
            ['Data Source', 'World Development Indicators', None],
            ['Last Updated Date', '2026-12-16', None],
            [None, None, None],
            ['Country Name', 'Country Code', 1960],
        ])
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _mock_response(200, content=meta_only_zip),
            _mock_response(
                200,
                content=empty_excel,
                headers={
                    'Content-Disposition':
                        'attachment; filename=API_SH.DTH.OCVD.ZS_DS2_en_excel_v2_28764.xlsx'
                },
            ),
        ]

        status, filename = download.download_indicator('SH.DTH.OCVD.ZS',
                                                       '2',
                                                       self.output_dir,
                                                       session=session)

        self.assertEqual(status, 'empty_upstream')
        self.assertIsNone(filename)
        self.assertEqual(os.listdir(self.output_dir), [])

    def test_download_indicator_metadata_only_zip_recovers_from_populated_excel(
            self):
        meta_only_zip = _make_zip_bytes({
            'Metadata_Indicator_API_SH.DTH.OCVD.ZS_DS2_en_csv_v2_28709.csv':
                b'meta',
        })
        populated_excel = _make_excel_bytes([
            ['Data Source', 'World Development Indicators', None, None],
            ['Last Updated Date', '2026-12-16', None, None],
            [None, None, None, None],
            ['Country Name', 'Country Code', 'Indicator Code', 2020],
            ['United States', 'USA', 'SH.DTH.OCVD.ZS', 1.5],
        ])
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _mock_response(200, content=meta_only_zip),
            _mock_response(
                200,
                content=populated_excel,
                headers={
                    'Content-Disposition':
                        'attachment; filename=API_SH.DTH.OCVD.ZS_DS2_en_excel_v2_28764.xlsx'
                },
            ),
        ]

        status, filename = download.download_indicator('SH.DTH.OCVD.ZS',
                                                       '2',
                                                       self.output_dir,
                                                       session=session)

        self.assertEqual(status, 'downloaded_excel_fallback')
        self.assertEqual(filename,
                         'API_SH.DTH.OCVD.ZS_DS2_en_excel_v2_28764.xlsx')
        self.assertTrue(os.path.exists(os.path.join(self.output_dir, filename)))

    def test_download_indicator_skips_invalid_xml_120_when_not_in_catalog(self):
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _mock_response(
            200, content=_INVALID_INDICATOR_XML)

        status, filename = download.download_indicator('fin1.t.d',
                                                       None,
                                                       self.output_dir,
                                                       session=session)

        self.assertEqual(status, 'skipped_invalid_indicator')
        self.assertIsNone(filename)

    @mock.patch.object(download.time, 'sleep')
    def test_download_indicator_fails_on_invalid_xml_120_for_catalog_indicator(
            self, mock_sleep):
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _mock_response(
            200, content=_INVALID_INDICATOR_XML)

        with self.assertRaisesRegex(RuntimeError, r'Non-ZIP response'):
            download.download_indicator('SP.POP.TOTL',
                                        '2',
                                        self.output_dir,
                                        session=session,
                                        max_retries=2,
                                        backoff_base=0.1)

        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    @mock.patch.object(download.time, 'sleep')
    def test_download_indicator_fails_on_html_200_soft_error(self, mock_sleep):
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _mock_response(
            200, content=b'<html><body>Service Unavailable</body></html>')

        with self.assertRaisesRegex(RuntimeError, r'Non-ZIP response'):
            download.download_indicator('SP.POP.TOTL',
                                        '2',
                                        self.output_dir,
                                        session=session,
                                        max_retries=2,
                                        backoff_base=0.1)

        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    @mock.patch.object(download.time, 'sleep')
    def test_download_indicator_fails_on_corrupt_zip(self, mock_sleep):
        corrupt_zip = bytearray(
            _make_zip_bytes({
                'API_SP.POP.TOTL_DS2_en_csv_v2_1.csv':
                    _SAMPLE_WB_CSV.encode('utf-8'),
            }))
        # Corrupt compressed payload bytes while keeping ZIP headers intact.
        for idx in range(40, min(80, len(corrupt_zip))):
            corrupt_zip[idx] ^= 0xFF
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _mock_response(200,
                                                  content=bytes(corrupt_zip))

        with self.assertRaisesRegex(RuntimeError, r'Corrupt ZIP archive'):
            download.download_indicator('SP.POP.TOTL',
                                        '2',
                                        self.output_dir,
                                        session=session,
                                        max_retries=2,
                                        backoff_base=0.1)

        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(mock_sleep.call_count, 1)

    def test_process_config_redownloads_when_recorded_file_missing(self):
        config_path = os.path.join(self.tmp_dir.name, 'config.json')
        initial_config = [{
            'series_id':
                'MISSING.IND',
            'URL':
                'https://api.worldbank.org/v2/en/indicator/MISSING.IND?downloadformat=csv',
            'is_downloaded':
                True,
            'file':
                'API_MISSING.IND_DS2_en_csv_v2_1.csv',
        }]
        with open(config_path, 'w', encoding='utf-8') as f:
            json.dump(initial_config, f)

        zip_bytes = _make_zip_bytes({
            'API_MISSING.IND_DS2_en_csv_v2_2.csv':
                _SAMPLE_WB_CSV.encode('utf-8'),
        })
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _mock_response(200, content=zip_bytes)

        summary = download.process_config(
            config_path=config_path,
            indicator_sources={'MISSING.IND': '2'},
            output_dir=self.output_dir,
            session=session,
        )

        self.assertEqual(summary['resumed'], 0)
        self.assertEqual(summary['downloaded_csv'], 1)
        self.assertEqual(summary['failed'], 0)
        self.assertTrue(
            os.path.exists(
                os.path.join(self.output_dir,
                             'API_MISSING.IND_DS2_en_csv_v2_2.csv')))

    def test_process_config_preserves_uppercase_url_and_resumes_idempotently(
            self):
        existing_csv = os.path.join(self.output_dir,
                                    'API_DONE.IND_DS2_en_csv_v2_1.csv')
        with open(existing_csv, 'w', encoding='utf-8') as f:
            f.write(_SAMPLE_WB_CSV)

        config_path = os.path.join(self.tmp_dir.name, 'config.json')
        initial_config = [
            # Legacy lowercase 'url' key from prior runs must still resume cleanly.
            {
                'url':
                    'https://api.worldbank.org/v2/en/indicator/DONE.IND?downloadformat=csv',
                'is_downloaded':
                    True,
                'file':
                    'API_DONE.IND_DS2_en_csv_v2_1.csv',
            },
            {
                'series_id':
                    'NEW.IND',
                'URL':
                    'https://api.worldbank.org/v2/en/indicator/NEW.IND?downloadformat=csv',
                'is_downloaded':
                    False,
            },
        ]
        with open(config_path, 'w', encoding='utf-8') as f:
            json.dump(initial_config, f)

        zip_bytes = _make_zip_bytes({
            'API_NEW.IND_DS2_en_csv_v2_2.csv': _SAMPLE_WB_CSV.encode('utf-8'),
        })
        session = mock.Mock(spec=requests.Session)
        session.get.return_value = _mock_response(200, content=zip_bytes)

        summary = download.process_config(
            config_path=config_path,
            indicator_sources={
                'DONE.IND': '2',
                'NEW.IND': '2'
            },
            output_dir=self.output_dir,
            session=session,
        )

        self.assertEqual(summary['resumed'], 1)
        self.assertEqual(summary['downloaded_csv'], 1)
        self.assertEqual(summary['failed'], 0)
        self.assertEqual(session.get.call_count, 1)

        with open(config_path, 'r', encoding='utf-8') as f:
            updated = json.load(f)
        self.assertEqual(len(updated), 2)
        for entry in updated:
            self.assertIn('URL', entry)
            self.assertNotIn('url', entry)
            self.assertTrue(entry['is_downloaded'])

    def test_process_config_does_not_truncate_config_on_failure(self):
        config_path = os.path.join(self.tmp_dir.name, 'config.json')
        initial_config = [
            {
                'series_id':
                    'IND.1',
                'URL':
                    'https://api.worldbank.org/v2/en/indicator/IND.1?downloadformat=csv',
                'is_downloaded':
                    False,
            },
            {
                'series_id':
                    'IND.2',
                'URL':
                    'https://api.worldbank.org/v2/en/indicator/IND.2?downloadformat=csv',
                'is_downloaded':
                    False,
            },
        ]
        with open(config_path, 'w', encoding='utf-8') as f:
            json.dump(initial_config, f)

        zip_bytes = _make_zip_bytes({
            'API_IND.2_DS2_en_csv_v2_2.csv': _SAMPLE_WB_CSV.encode('utf-8'),
        })
        session = mock.Mock(spec=requests.Session)
        session.get.side_effect = [
            _mock_response(status_code=404, content=b'Not Found'),
            _mock_response(status_code=200, content=zip_bytes),
        ]

        summary = download.process_config(
            config_path=config_path,
            indicator_sources={
                'IND.1': '2',
                'IND.2': '2'
            },
            output_dir=self.output_dir,
            session=session,
        )

        self.assertEqual(summary['failed'], 1)
        self.assertEqual(summary['downloaded_csv'], 1)
        with open(config_path, 'r', encoding='utf-8') as f:
            updated = json.load(f)
        self.assertEqual(len(updated), 2)
        self.assertFalse(updated[0]['is_downloaded'])
        self.assertEqual(updated[0]['status'], 'failed')
        self.assertTrue(updated[1]['is_downloaded'])

    def test_main_raises_runtime_error_when_any_indicator_fails(self):
        statvar_path = os.path.join(self.tmp_dir.name, 'statvars.csv')
        with open(statvar_path, 'w', encoding='utf-8') as f:
            f.write('seriescode,unit,StatVar\n'
                    'IND.FAIL,,worldBank/IND_FAIL\n'
                    'IND.OK,,worldBank/IND_OK\n')
        gcs_out = os.path.join(self.tmp_dir.name, 'gcs_output')
        cfg_path = os.path.join(gcs_out, 'config.json')
        out_dir = os.path.join(gcs_out, 'input_files')

        catalog_resp = _mock_response(
            200,
            json_data=[{
                'page': 1,
                'pages': 1
            },
                       [
                           {
                               'id': 'IND.FAIL',
                               'source': {
                                   'id': '2'
                               }
                           },
                           {
                               'id': 'IND.OK',
                               'source': {
                                   'id': '2'
                               }
                           },
                       ]],
        )
        ok_zip = _make_zip_bytes({
            'API_IND.OK_DS2_en_csv_v2_1.csv': _SAMPLE_WB_CSV.encode('utf-8'),
        })

        with (
                mock.patch.object(download, '_GCS_OUTPUT_DIR', gcs_out),
                mock.patch.object(download, 'target_folder', out_dir),
                mock.patch.object(download, 'input_statvar_file', statvar_path),
                mock.patch.object(download, 'config_file', cfg_path),
                mock.patch.object(download.log_util, 'configure_logging'),
                mock.patch.object(download.requests, 'Session') as
                mock_sess_cls,
        ):
            mock_sess = mock_sess_cls.return_value.__enter__.return_value
            mock_sess.get.side_effect = [
                catalog_resp,
                _mock_response(status_code=404, content=b'Not Found'),
                _mock_response(status_code=200, content=ok_zip),
            ]
            with self.assertRaisesRegex(
                    RuntimeError,
                    r'Failed to download 1 of 2 World Bank indicators.*IND\.FAIL',
            ):
                download.main([])


if __name__ == '__main__':
    unittest.main()
