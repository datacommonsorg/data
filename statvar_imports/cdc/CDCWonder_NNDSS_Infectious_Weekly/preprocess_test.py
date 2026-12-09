# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Unit tests for CDCWonder_NNDSS_Infectious_Weekly preprocess.py."""

import csv
import datetime
import os
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlparse

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.cdc.CDCWonder_NNDSS_Infectious_Weekly import preprocess

SAMPLE_SODA3_HEADER = [
    'Reporting Area',
    'Current MMWR Year',
    'MMWR WEEK',
    'Label',
    'Current week',
    'Current week, flag',
    'Previous 52 week Max',
    'Previous 52 weeks Max, flag',
]


class PreprocessTest(unittest.TestCase):

    def test_source_url_matches_input_filename(self):
        parsed = urlparse(preprocess.SOURCE_URL)
        self.assertEqual(parsed.netloc, 'data.cdc.gov')
        self.assertEqual(parsed.path, '/api/v3/views/x9gk-5huc/export.csv')
        self.assertEqual(os.path.basename(preprocess.INPUT_FILE),
                         os.path.basename(parsed.path))

    def test_get_mmwr_week_start_date_valid(self):
        # 2022-01-01 is Saturday (isoweekday=6 > 3) -> week 1 starts 2022-01-02.
        self.assertEqual(preprocess.get_mmwr_week_start_date(2022, 1),
                         datetime.date(2022, 1, 2))
        self.assertEqual(preprocess.get_mmwr_week_start_date('2022', '10'),
                         datetime.date(2022, 3, 6))
        # 2025-01-01 is Wednesday (isoweekday=3 <= 3) -> week 1 starts 2024-12-29.
        self.assertEqual(preprocess.get_mmwr_week_start_date(2025, 1),
                         datetime.date(2024, 12, 29))
        # Verify no arbitrary future-year cutoff blocks valid future dates.
        self.assertIsInstance(preprocess.get_mmwr_week_start_date(2150, 1),
                              datetime.date)

    def test_get_mmwr_week_start_date_invalid(self):
        self.assertIsNone(preprocess.get_mmwr_week_start_date(2022, 0))
        self.assertIsNone(preprocess.get_mmwr_week_start_date(2022, 54))
        self.assertIsNone(preprocess.get_mmwr_week_start_date(0, 1))
        self.assertIsNone(preprocess.get_mmwr_week_start_date(-5, 1))
        self.assertIsNone(preprocess.get_mmwr_week_start_date(99999, 1))
        self.assertIsNone(preprocess.get_mmwr_week_start_date(None, 1))
        self.assertIsNone(preprocess.get_mmwr_week_start_date('bad', 'week'))

    def test_preprocess_data_preserves_raw_input_and_writes_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_path = os.path.join(tmpdir, 'export.csv')
            output_path = os.path.join(tmpdir, 'NNDSS_Weekly_Data.csv')
            with open(raw_path, 'w', encoding='utf-8', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(SAMPLE_SODA3_HEADER)
                writer.writerow([
                    'US RESIDENTS', '2022', '10', 'Anthrax', '', '-', '0', '-'
                ])
                writer.writerow(
                    ['CONNECTICUT', '2025', '1', 'Anthrax', '', '-', '2', '-'])

            with open(raw_path, 'r', encoding='utf-8') as f:
                raw_before = f.read()

            preprocess.preprocess_data(raw_path, output_path)

            self.assertFalse(os.path.exists(output_path + '.tmp'))
            with open(raw_path, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read(), raw_before)

            with open(output_path, 'r', encoding='utf-8', newline='') as f:
                rows = list(csv.reader(f))

            self.assertEqual(
                rows[0],
                [
                    'Reporting Area',
                    'Current MMWR Year',
                    'MMWR WEEK',
                    'observationDate',
                    'Label',
                    'Current week',
                    'Current week, flag',
                    'Previous 52 week Max',
                    'Previous 52 weeks Max, flag',
                ],
            )
            self.assertEqual(rows[1][3], '2022-03-06')
            self.assertEqual(rows[2][3], '2024-12-29')

    def test_preprocess_data_missing_required_columns_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_path = os.path.join(tmpdir, 'export.csv')
            output_path = os.path.join(tmpdir, 'NNDSS_Weekly_Data.csv')
            with open(raw_path, 'w', encoding='utf-8', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(['Reporting Area', 'Label'])
                writer.writerow(['US RESIDENTS', 'Anthrax'])

            with self.assertRaises(RuntimeError):
                preprocess.preprocess_data(raw_path, output_path)
            self.assertFalse(os.path.exists(output_path + '.tmp'))
            self.assertFalse(os.path.exists(output_path))

    def test_preprocess_data_empty_rows_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            raw_path = os.path.join(tmpdir, 'export.csv')
            output_path = os.path.join(tmpdir, 'NNDSS_Weekly_Data.csv')
            with open(raw_path, 'w', encoding='utf-8', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(SAMPLE_SODA3_HEADER)

            with self.assertRaises(RuntimeError):
                preprocess.preprocess_data(raw_path, output_path)
            self.assertFalse(os.path.exists(output_path + '.tmp'))
            self.assertFalse(os.path.exists(output_path))

    def test_main_raises_on_download_failure_and_removes_stale_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_file = os.path.join(tmpdir, 'export.csv')
            new_file = os.path.join(tmpdir, 'NNDSS_Weekly_Data.csv')
            with open(input_file, 'w', encoding='utf-8') as f:
                f.write('stale content')

            with (
                    mock.patch.object(preprocess, 'INPUT_DIR', tmpdir),
                    mock.patch.object(preprocess, 'INPUT_FILE', input_file),
                    mock.patch.object(preprocess, 'NEW_FILE', new_file),
                    mock.patch.object(preprocess,
                                      'download_file',
                                      return_value=False) as mock_download,
            ):
                with self.assertRaises(FileNotFoundError) as cm:
                    preprocess.main(['preprocess.py'])

            self.assertIn(preprocess.SOURCE_URL, str(cm.exception))
            mock_download.assert_called_once()
            self.assertFalse(os.path.exists(input_file))
            self.assertFalse(os.path.exists(new_file))

    def test_main_raises_on_download_exception(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_file = os.path.join(tmpdir, 'export.csv')
            new_file = os.path.join(tmpdir, 'NNDSS_Weekly_Data.csv')

            with (
                    mock.patch.object(preprocess, 'INPUT_DIR', tmpdir),
                    mock.patch.object(preprocess, 'INPUT_FILE', input_file),
                    mock.patch.object(preprocess, 'NEW_FILE', new_file),
                    mock.patch.object(preprocess,
                                      'download_file',
                                      side_effect=OSError('network error')),
            ):
                with self.assertRaises(RuntimeError) as cm:
                    preprocess.main(['preprocess.py'])

            self.assertIn(preprocess.SOURCE_URL, str(cm.exception))
            self.assertIsInstance(cm.exception.__cause__, OSError)

    def test_main_raises_on_small_binary_error_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_file = os.path.join(tmpdir, 'export.csv')
            new_file = os.path.join(tmpdir, 'NNDSS_Weekly_Data.csv')

            def fake_download(**kwargs):
                del kwargs
                with open(input_file, 'wb') as f:
                    f.write(b'\xff\xfe<html>410 Gone</html>')
                return True

            with (
                    mock.patch.object(preprocess, 'INPUT_DIR', tmpdir),
                    mock.patch.object(preprocess, 'INPUT_FILE', input_file),
                    mock.patch.object(preprocess, 'NEW_FILE', new_file),
                    mock.patch.object(preprocess,
                                      'download_file',
                                      side_effect=fake_download),
            ):
                with self.assertRaises(ValueError) as cm:
                    preprocess.main(['preprocess.py'])

            self.assertIn(preprocess.SOURCE_URL, str(cm.exception))
            self.assertFalse(os.path.exists(new_file))

    def test_main_raises_on_large_html_or_json_soft_404(self):
        for payload in (
                '<!DOCTYPE html><html><body>Not Found' + ' ' * 120000 +
                '</body></html>',
                '\ufeff<!DOCTYPE html><html><body>Not Found' + ' ' * 120000 +
                '</body></html>',
                '{"code": "feature_deprecated", "error": true, "pad": "' +
                'x' * 120000 + '"}',
        ):
            with self.subTest(prefix=payload[:15]):
                with tempfile.TemporaryDirectory() as tmpdir:
                    input_file = os.path.join(tmpdir, 'export.csv')
                    new_file = os.path.join(tmpdir, 'NNDSS_Weekly_Data.csv')

                    def fake_download(target_file=input_file,
                                      content=payload,
                                      **kwargs):
                        del kwargs
                        with open(target_file, 'w', encoding='utf-8') as f:
                            f.write(content)
                        return True

                    with (
                            mock.patch.object(preprocess, 'INPUT_DIR', tmpdir),
                            mock.patch.object(preprocess, 'INPUT_FILE',
                                              input_file),
                            mock.patch.object(preprocess, 'NEW_FILE', new_file),
                            mock.patch.object(preprocess,
                                              'download_file',
                                              side_effect=fake_download),
                    ):
                        with self.assertRaises(ValueError) as cm:
                            preprocess.main(['preprocess.py'])

                    self.assertIn('not valid CSV', str(cm.exception))
                    self.assertFalse(os.path.exists(new_file))

    def test_main_end_to_end_success_preserves_raw_source(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            input_file = os.path.join(tmpdir, 'export.csv')
            new_file = os.path.join(tmpdir, 'NNDSS_Weekly_Data.csv')

            def fake_download(**kwargs):
                del kwargs
                with open(input_file, 'w', encoding='utf-8', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerow(SAMPLE_SODA3_HEADER)
                    # Write enough rows to exceed the 0.1 MB guard.
                    for _ in range(3000):
                        writer.writerow([
                            'US RESIDENTS', '2022', '10', 'Anthrax', '', '-',
                            '0', '-'
                        ])
                return True

            with (
                    mock.patch.object(preprocess, 'INPUT_DIR', tmpdir),
                    mock.patch.object(preprocess, 'INPUT_FILE', input_file),
                    mock.patch.object(preprocess, 'NEW_FILE', new_file),
                    mock.patch.object(preprocess,
                                      'download_file',
                                      side_effect=fake_download),
            ):
                preprocess.main(['preprocess.py'])

            # Raw source file stays intact; transformed output written separately.
            self.assertTrue(os.path.exists(input_file))
            self.assertTrue(os.path.exists(new_file))
            with open(input_file, 'r', encoding='utf-8', newline='') as f:
                raw_header = next(csv.reader(f))
            with open(new_file, 'r', encoding='utf-8', newline='') as f:
                reader = csv.reader(f)
                header = next(reader)
                first_row = next(reader)
            self.assertEqual(raw_header, SAMPLE_SODA3_HEADER)
            self.assertEqual(header[3], 'observationDate')
            self.assertEqual(first_row[3], '2022-03-06')


if __name__ == '__main__':
    unittest.main()
