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
"""Unit tests for USFed_ConstantMaturityRates download script."""

import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.us_fed.treasury_constant_maturity_rates import download

_SAMPLE_HEADER = (
    '"Series Description","1M","3M","6M","1Y","2Y","3Y","5Y","7Y","10Y","20Y","30Y"\n'
    '"Unit:","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year","Percent:_Per_Year"\n'
    '"Multiplier:","1","1","1","1","1","1","1","1","1","1","1"\n'
    '"Currency:","NA","NA","NA","NA","NA","NA","NA","NA","NA","NA","NA"\n'
    '"Unique Identifier:","H15/1M","H15/3M","H15/6M","H15/1Y","H15/2Y","H15/3Y","H15/5Y","H15/7Y","H15/10Y","H15/20Y","H15/30Y"\n'
    '"Time Period","RIFLGFCM01_N.B","RIFLGFCM03_N.B","RIFLGFCM06_N.B",'
    '"RIFLGFCY01_N.B","RIFLGFCY02_N.B","RIFLGFCY03_N.B","RIFLGFCY05_N.B",'
    '"RIFLGFCY07_N.B","RIFLGFCY10_N.B","RIFLGFCY20_N.B","RIFLGFCY30_N.B"\n')


def _build_valid_csv(num_data_rows: int = 5) -> str:
    rows = [_SAMPLE_HEADER]
    for i in range(1, num_data_rows + 1):
        rows.append(f'2026-01-{i:02d},4.30,4.25,4.20,4.15,4.10,4.05,4.00,'
                    f'4.10,4.20,4.50,4.60\n')
    return ''.join(rows)


class DownloadTest(unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_download_success_atomic_publish(self, mock_dl):
        sample_csv = _build_valid_csv(num_data_rows=5)

        def _fake_download(**kwargs):
            with open(kwargs['output_file'], 'w', encoding='utf-8') as f:
                f.write(sample_csv)
            return kwargs['output_file']

        mock_dl.side_effect = _fake_download

        output_path = download.download_h15_csv(
            output_dir=self.temp_dir.name,
            url='https://example.test/h15.csv',
            min_rows=5,
            timeout=30,
            retries=2,
        )

        expected_path = os.path.join(self.temp_dir.name,
                                     download.OUTPUT_FILENAME)
        self.assertEqual(output_path, expected_path)
        self.assertTrue(os.path.exists(expected_path))
        with open(expected_path, 'r', encoding='utf-8') as f:
            self.assertEqual(f.read(), sample_csv)

        # Ensure no stray temporary files remain.
        self.assertEqual(os.listdir(self.temp_dir.name),
                         [download.OUTPUT_FILENAME])

        mock_dl.assert_called_once()
        _, kwargs = mock_dl.call_args
        self.assertEqual(kwargs['url'], 'https://example.test/h15.csv')
        self.assertEqual(kwargs['headers'], download.DEFAULT_HEADERS)
        self.assertEqual(kwargs['timeout'], 30)
        self.assertEqual(kwargs['retries'], 2)
        self.assertTrue(kwargs['overwrite'])

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_download_http_failure_raises_and_cleans_up(self, mock_dl):
        mock_dl.return_value = None

        with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
            download.download_h15_csv(output_dir=self.temp_dir.name, min_rows=1)

        self.assertEqual(os.listdir(self.temp_dir.name), [])

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_soft_404_html_raises_and_preserves_existing_file(self, mock_dl):
        existing = os.path.join(self.temp_dir.name, download.OUTPUT_FILENAME)
        with open(existing, 'w', encoding='utf-8') as f:
            f.write('previous-good-data')

        def _fake_soft_404(**kwargs):
            with open(kwargs['output_file'], 'w', encoding='utf-8') as f:
                f.write(
                    '<html>\n<body>\n<h1>404 Not Found</h1>\n'
                    '<p>a</p>\n<p>b</p>\n<p>c</p>\n<p>d</p>\n</body>\n</html>\n'
                )
            return kwargs['output_file']

        mock_dl.side_effect = _fake_soft_404

        with self.assertRaisesRegex(RuntimeError, 'Unexpected CSV header'):
            download.download_h15_csv(output_dir=self.temp_dir.name, min_rows=1)

        # Existing file untouched and temp file deleted.
        self.assertEqual(os.listdir(self.temp_dir.name),
                         [download.OUTPUT_FILENAME])
        with open(existing, 'r', encoding='utf-8') as f:
            self.assertEqual(f.read(), 'previous-good-data')

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_insufficient_rows_raises_and_cleans_up(self, mock_dl):
        sample_csv = _build_valid_csv(num_data_rows=2)

        def _fake_short(**kwargs):
            with open(kwargs['output_file'], 'w', encoding='utf-8') as f:
                f.write(sample_csv)
            return kwargs['output_file']

        mock_dl.side_effect = _fake_short

        with self.assertRaisesRegex(RuntimeError, 'Insufficient data rows'):
            download.download_h15_csv(output_dir=self.temp_dir.name, min_rows=5)

        self.assertEqual(os.listdir(self.temp_dir.name), [])

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_empty_file_raises_and_cleans_up(self, mock_dl):

        def _fake_empty(**kwargs):
            with open(kwargs['output_file'], 'w', encoding='utf-8') as f:
                f.write('')
            return kwargs['output_file']

        mock_dl.side_effect = _fake_empty

        with self.assertRaisesRegex(RuntimeError, 'Downloaded empty file'):
            download.download_h15_csv(output_dir=self.temp_dir.name, min_rows=1)

        self.assertEqual(os.listdir(self.temp_dir.name), [])

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_truncated_header_only_raises_and_cleans_up(self, mock_dl):

        def _fake_truncated(**kwargs):
            with open(kwargs['output_file'], 'w', encoding='utf-8') as f:
                f.write(_SAMPLE_HEADER)
            return kwargs['output_file']

        mock_dl.side_effect = _fake_truncated

        with self.assertRaisesRegex(RuntimeError,
                                    'Invalid or soft-404 response'):
            download.download_h15_csv(output_dir=self.temp_dir.name, min_rows=1)

        self.assertEqual(os.listdir(self.temp_dir.name), [])

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_missing_expected_series_column_raises_and_cleans_up(self, mock_dl):

        def _fake_missing_col(**kwargs):
            with open(kwargs['output_file'], 'w', encoding='utf-8') as f:
                f.write(
                    _SAMPLE_HEADER.replace('"RIFLGFCY30_N.B"',
                                           '"UNEXPECTED_COL"'))
                f.write('2026-01-01,4.30,4.25,4.20,4.15,4.10,4.05,4.00,'
                        '4.10,4.20,4.50,4.60\n')
            return kwargs['output_file']

        mock_dl.side_effect = _fake_missing_col

        with self.assertRaisesRegex(RuntimeError,
                                    'Missing expected H.15 series columns'):
            download.download_h15_csv(output_dir=self.temp_dir.name, min_rows=1)

        self.assertEqual(os.listdir(self.temp_dir.name), [])

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_case_insensitive_time_period_and_arbitrary_row1_succeeds(
            self, mock_dl):
        sample_csv = _build_valid_csv(num_data_rows=2).replace(
            '"Series Description"',
            '"Updated Label"').replace('"Time Period"', '"time period"')

        def _fake_download(**kwargs):
            with open(kwargs['output_file'], 'w', encoding='utf-8') as f:
                f.write(sample_csv)
            return kwargs['output_file']

        mock_dl.side_effect = _fake_download

        output_path = download.download_h15_csv(output_dir=self.temp_dir.name,
                                                min_rows=2)
        self.assertTrue(os.path.exists(output_path))

    def test_resolve_relative_output_dir_uses_script_dir(self):
        resolved = download._resolve_output_dir('artifacts/test/input_files')
        self.assertEqual(
            resolved,
            os.path.join(download._SCRIPT_DIR, 'artifacts/test/input_files'),
        )


if __name__ == '__main__':
    unittest.main()
