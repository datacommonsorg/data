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
"""Unit tests for doctoratedegreeemployment download_script.py."""

import os
import tempfile
import unittest
from unittest import mock

import openpyxl

from statvar_imports.doctoratedegreeemployment import download_script


def _create_test_xlsx(path: str, table_label: str, title: str) -> None:
    """Writes a minimal valid .xlsx workbook for download validation tests."""
    wb = openpyxl.Workbook()
    try:
        ws = wb.active
        ws.title = table_label
        ws.append([table_label])
        ws.append([title])
        ws.append(['(Number)'])
        ws.append([
            'Occupation, sex, race, and ethnicity',
            'Total',
            'Tenured',
            'On tenure track',
            'Not on tenure track',
            'Tenure not applicable',
        ])
        ws.append(['All occupations', 100, 50, 20, 15, 15])
        wb.save(path)
    finally:
        wb.close()


class DownloadScriptTest(unittest.TestCase):
    """Tests for downloading and validating WMPD Excel files."""

    def test_run_downloads_and_validates_both_years(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            source_dir = os.path.join(tmp_dir, 'source_files')

            def fake_download(url, output_file, **_kwargs):
                if 'wmpd19-sr-tab09-026.xlsx' in url:
                    _create_test_xlsx(
                        output_file,
                        'Table 9-26',
                        'Science, engineering, and health doctorate holders '
                        'employed in universities and 4-year colleges: 2017',
                    )
                elif 'nsf21321-tab009-029.xlsx' in url:
                    _create_test_xlsx(
                        output_file,
                        'Table 9-29',
                        'Science, engineering, and health doctorate holders '
                        'employed in universities and 4-year colleges: 2019',
                    )
                else:
                    raise AssertionError(f'Unexpected URL: {url}')
                return output_file

            with mock.patch.object(download_script,
                                   'download_file_from_url',
                                   side_effect=fake_download) as mock_dl:
                paths = download_script.run(source_dir)

            self.assertEqual(mock_dl.call_count, 2)
            self.assertEqual(
                [os.path.basename(p) for p in paths],
                ['wmpd19-sr-tab09-026.xlsx', 'nsf21321-tab009-029.xlsx'],
            )
            for path in paths:
                self.assertTrue(os.path.isfile(path))
            leftovers = [f for f in os.listdir(source_dir) if '.tmp' in f]
            self.assertEqual(leftovers, [])

    def test_rejects_soft_404_html_payload(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_path = os.path.join(tmp_dir, 'wmpd19-sr-tab09-026.xlsx')

            def fake_html(*, output_file, **_kwargs):
                with open(output_file, 'wb') as fp:
                    fp.write(b'<html><title>404 Page Not Found</title></html>')
                return output_file

            with mock.patch.object(download_script,
                                   'download_file_from_url',
                                   side_effect=fake_html):
                with self.assertRaises(RuntimeError):
                    download_script.download_raw_xlsx(
                        url='https://example.com/wmpd19-sr-tab09-026.xlsx',
                        dest_path=dest_path,
                        expected_table_label='Table 9-26',
                        expected_year=2017,
                    )

            self.assertFalse(os.path.exists(dest_path))
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_rejects_legacy_ole2_xls_payload(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_path = os.path.join(tmp_dir, 'wmpd19-sr-tab09-026.xlsx')

            def fake_xls(*, output_file, **_kwargs):
                with open(output_file, 'wb') as fp:
                    fp.write(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1legacy-xls')
                return output_file

            with mock.patch.object(download_script,
                                   'download_file_from_url',
                                   side_effect=fake_xls):
                with self.assertRaises(ValueError):
                    download_script.download_raw_xlsx(
                        url='https://example.com/wmpd19-sr-tab09-026.xlsx',
                        dest_path=dest_path,
                        expected_table_label='Table 9-26',
                        expected_year=2017,
                    )

            self.assertFalse(os.path.exists(dest_path))
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_rejects_mismatched_table_label_or_year(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_path = os.path.join(tmp_dir, 'nsf21321-tab009-029.xlsx')

            def fake_wrong_table(*, output_file, **_kwargs):
                _create_test_xlsx(
                    output_file,
                    'Table 9-99',
                    'Science, engineering, and health doctorate holders: 2019',
                )
                return output_file

            with mock.patch.object(download_script,
                                   'download_file_from_url',
                                   side_effect=fake_wrong_table):
                with self.assertRaises(ValueError):
                    download_script.download_raw_xlsx(
                        url='https://example.com/nsf21321-tab009-029.xlsx',
                        dest_path=dest_path,
                        expected_table_label='Table 9-29',
                        expected_year=2019,
                    )

            self.assertFalse(os.path.exists(dest_path))

            def fake_wrong_year(*, output_file, **_kwargs):
                _create_test_xlsx(
                    output_file,
                    'Table 9-29',
                    'Science, engineering, and health doctorate holders: 2017',
                )
                return output_file

            with mock.patch.object(download_script,
                                   'download_file_from_url',
                                   side_effect=fake_wrong_year):
                with self.assertRaises(ValueError):
                    download_script.download_raw_xlsx(
                        url='https://example.com/nsf21321-tab009-029.xlsx',
                        dest_path=dest_path,
                        expected_table_label='Table 9-29',
                        expected_year=2019,
                    )

            self.assertFalse(os.path.exists(dest_path))

    def test_raises_on_failed_download(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            dest_path = os.path.join(tmp_dir, 'wmpd19-sr-tab09-026.xlsx')
            with mock.patch.object(download_script,
                                   'download_file_from_url',
                                   return_value=None):
                with self.assertRaises(RuntimeError):
                    download_script.download_raw_xlsx(
                        url='https://example.com/wmpd19-sr-tab09-026.xlsx',
                        dest_path=dest_path,
                        expected_table_label='Table 9-26',
                        expected_year=2017,
                    )

            self.assertFalse(os.path.exists(dest_path))

    def test_rejects_empty_leading_rows(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            xlsx_path = os.path.join(tmp_dir, 'empty_rows.xlsx')
            _create_test_xlsx(xlsx_path, 'Table 9-26', 'placeholder 2017')
            mock_ws = mock.Mock()
            mock_ws.iter_rows.return_value = [(), ()]
            mock_wb = mock.Mock(active=mock_ws)
            with mock.patch.object(download_script.openpyxl,
                                   'load_workbook',
                                   return_value=mock_wb):
                with self.assertRaises(ValueError) as ctx:
                    download_script.validate_xlsx_workbook(
                        xlsx_path, 'Table 9-26', 2017)
            self.assertIn('Table 9-26', str(ctx.exception))
            self.assertIn(xlsx_path, str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
