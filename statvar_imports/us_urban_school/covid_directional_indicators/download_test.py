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
        mock_resp = mock.Mock()
        mock_resp.content = _make_zip_bytes(
            'SCH/COVID Directional Indicators and Items.csv', csv_body)
        mock_resp.headers = {'Content-Type': 'application/x-zip-compressed'}
        mock_download.return_value = mock_resp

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
        mock_resp = mock.Mock()
        mock_resp.content = _make_zip_bytes(
            'CRDC/School/COVID Directional Indicators.csv', csv_body)
        mock_resp.headers = {'Content-Type': 'application/x-zip-compressed'}
        mock_download.return_value = mock_resp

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
        mock_resp = mock.Mock()
        mock_resp.content = b'<!DOCTYPE html><html><body>Not found</body></html>'
        mock_resp.headers = {'Content-Type': 'text/html'}
        mock_download.return_value = mock_resp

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


if __name__ == '__main__':
    unittest.main()
