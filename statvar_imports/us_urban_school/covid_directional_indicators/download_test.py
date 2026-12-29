# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for COVID Directional Indicators download script."""

import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

import pandas as pd
import requests

from statvar_imports.us_urban_school.covid_directional_indicators import download


def _make_zip_bytes(member_name: str, csv_content: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr(member_name, csv_content)
    return buf.getvalue()


class DownloadTest(unittest.TestCase):

    def test_hardcoded_configs_include_2023_24(self):
        self.assertIn('2023-24', download.HARDCODED_CONFIGS)
        self.assertEqual(download.HARDCODED_CONFIGS['2023-24']['final_year'],
                         2024)
        self.assertEqual(download.HARDCODED_CONFIGS['2021-22']['final_year'],
                         2022)
        self.assertEqual(download.HARDCODED_CONFIGS['2020-21']['final_year'],
                         2021)

    @mock.patch.object(download, 'download_url_with_retry')
    def test_download_and_extract_2023_24_csv(self, mock_download):
        csv_body = ('LEA_STATE,SCH_DIND_INSTRUCTIONTYPE,SCH_DIND_REMOTETYPE\n'
                    'CA,A,-9\n')
        mock_download.return_value = (
            _make_zip_bytes('SCH/COVID Directional Indicators and Items.csv',
                            csv_body),
            'application/x-zip-compressed',
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            download.download_and_extract('2023-24', {'final_year': 2024},
                                          'covid', out_dir)
            out_file = out_dir / '2024_COVID_Directional_Indicators.csv'
            self.assertTrue(out_file.is_file())
            df = pd.read_csv(out_file)
            self.assertEqual(list(df['YEAR']), [2024])
            self.assertEqual(list(df['LEA_STATE']), ['CA'])

    @mock.patch.object(download, 'download_url_with_retry')
    def test_download_and_extract_renames_virtualtype_column(
            self, mock_download):
        csv_body = ('LEA_STATE,SCH_DIND_INSTRUCTIONTYPE,'
                    'SCH_DIND_VIRTUALTYPE\nCA,C,B\n')
        mock_download.return_value = (
            _make_zip_bytes('CRDC/School/COVID Directional Indicators.csv',
                            csv_body),
            'application/x-zip-compressed',
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            download.download_and_extract('2020-21', {'final_year': 2021},
                                          'covid', out_dir)
            out_file = out_dir / '2021_COVID_Directional_Indicators.csv'
            df = pd.read_csv(out_file)
            self.assertIn('SCH_DIND_REMOTETYPE', df.columns)
            self.assertNotIn('SCH_DIND_VIRTUALTYPE', df.columns)
            self.assertEqual(list(df['YEAR']), [2021])

    @mock.patch.object(download, 'download_url_with_retry')
    def test_download_and_extract_rejects_soft_404_html(self, mock_download):
        mock_download.return_value = (
            b'<!DOCTYPE html><html><body>Not found</body></html>',
            'text/html',
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(RuntimeError) as ctx:
                download.download_and_extract('2024-25', {'final_year': 2025},
                                              'covid', Path(tmpdir))
            self.assertIn('not a valid ZIP archive', str(ctx.exception))

    @mock.patch.object(download, 'download_url_with_retry')
    def test_download_and_extract_skips_404(self, mock_download):
        mock_download.side_effect = FileNotFoundError('404')
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            download.download_and_extract('2025-26', {'final_year': 2026},
                                          'covid', out_dir)
            self.assertEqual(list(out_dir.iterdir()), [])

    @mock.patch.object(download.requests, 'head')
    @mock.patch.object(download.requests, 'get')
    def test_download_url_with_retry_skips_head_request(self, mock_get,
                                                        mock_head):
        mock_resp = mock.MagicMock()
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.raise_for_status.return_value = None
        mock_resp.content = b'zip-bytes'
        mock_resp.headers = {'Content-Type': 'application/zip'}
        mock_get.return_value = mock_resp

        payload, content_type = download.download_url_with_retry(
            'https://example.com/test.zip')
        self.assertEqual(payload, b'zip-bytes')
        self.assertEqual(content_type, 'application/zip')
        mock_head.assert_not_called()
        mock_resp.__exit__.assert_called_once()
        mock_get.assert_called_once_with('https://example.com/test.zip',
                                         stream=True,
                                         timeout=300)

    @mock.patch.object(download.requests, 'get')
    def test_download_url_with_retry_maps_404_to_file_not_found(self, mock_get):
        http_err = requests.exceptions.HTTPError('404 Not Found')
        http_err.response = mock.Mock(status_code=404)
        mock_resp = mock.MagicMock()
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.raise_for_status.side_effect = http_err
        mock_get.return_value = mock_resp

        with self.assertRaises(FileNotFoundError):
            download.download_url_with_retry('https://example.com/missing.zip')
        mock_resp.__exit__.assert_called_once()
        mock_get.assert_called_once_with('https://example.com/missing.zip',
                                         stream=True,
                                         timeout=300)

    @mock.patch('retry.api.time.sleep')
    @mock.patch.object(download.requests, 'get')
    def test_download_url_with_retry_retries_mid_stream_error(
            self, mock_get, mock_sleep):
        failing_resp = mock.MagicMock()
        failing_resp.__enter__.return_value = failing_resp
        failing_resp.raise_for_status.return_value = None
        type(failing_resp).content = mock.PropertyMock(
            side_effect=requests.exceptions.ChunkedEncodingError(
                'mid-stream disconnect'))

        ok_resp = mock.MagicMock()
        ok_resp.__enter__.return_value = ok_resp
        ok_resp.raise_for_status.return_value = None
        ok_resp.content = b'complete-zip'
        ok_resp.headers = {'Content-Type': 'application/x-zip-compressed'}

        mock_get.side_effect = [failing_resp, ok_resp]

        payload, content_type = download.download_url_with_retry(
            'https://example.com/flaky.zip')
        self.assertEqual(payload, b'complete-zip')
        self.assertEqual(content_type, 'application/x-zip-compressed')
        self.assertEqual(mock_get.call_count, 2)
        failing_resp.__exit__.assert_called_once()
        ok_resp.__exit__.assert_called_once()
        mock_sleep.assert_called_once_with(5)


if __name__ == '__main__':
    unittest.main()
