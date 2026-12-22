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
"""Unit tests for NewYork_Education download.py."""

import os
import tempfile
import unittest
from unittest import mock
import zipfile

import openpyxl

from statvar_imports.us_education.new_york_education import download


def _write_xlsx(path, sheets):
    wb = openpyxl.Workbook()
    first = True
    for name, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=name)
        ws.title = name
        first = False
        for row in rows:
            ws.append(row)
    wb.save(path)


class DownloadTest(unittest.TestCase):

    def test_download_files_preserves_raw_and_rejects_soft_404(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            stage_dir = os.path.join(tmp, 'stage')
            infohub_url = (
                'https://infohub.nyced.org/docs/default-source/'
                'default-document-library/school-ela-results-public.xlsx')

            def fake_ok(url, output_folder, **kwargs):
                _write_xlsx(os.path.join(output_folder, 'tmp.bin'),
                            {'ELA - Gender': [['DBN'], ['01M015']]})
                return True

            with mock.patch.object(download,
                                   'download_file',
                                   side_effect=fake_ok):
                download.download_files([infohub_url],
                                        raw_dir,
                                        copy_to_folder=stage_dir)
            self.assertTrue(
                os.path.isfile(
                    os.path.join(raw_dir, 'school-ela-results-public.xlsx')))
            self.assertTrue(
                os.path.isfile(
                    os.path.join(stage_dir, 'school-ela-results-public.xlsx')))

            def fake_html(url, output_folder, **kwargs):
                with open(os.path.join(output_folder, 'tmp.bin'), 'w') as f:
                    f.write('<html>404 Not Found</html>')
                return True

            with mock.patch.object(download,
                                   'download_file',
                                   side_effect=fake_html):
                with self.assertRaises(RuntimeError):
                    download.download_files([infohub_url], raw_dir)

    def test_download_zips_preserves_raw_and_raises_on_bad_or_empty_zip(self):
        zip_url = 'https://data.cityofnewyork.us/api/views/x/files/y?filename=test.zip'
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = os.path.join(tmp, 'raw')
            out_dir = os.path.join(tmp, 'source')
            os.makedirs(out_dir)

            def fake_valid_zip(url, output_folder, **kwargs):
                zp = os.path.join(output_folder, 'dl.zip')
                with zipfile.ZipFile(zp, 'w') as zf:
                    zf.writestr('school_data.csv', 'DBN,Year\n01M015,2012\n')
                    zf.writestr('citywide.csv', 'ignore\n')
                return True

            with mock.patch.object(download,
                                   'download_file',
                                   side_effect=fake_valid_zip):
                download.download_and_organize_zip_files([zip_url],
                                                         out_dir,
                                                         raw_folder=raw_dir)
            self.assertTrue(os.path.isfile(os.path.join(raw_dir, 'test.zip')))
            self.assertTrue(
                os.path.isfile(os.path.join(out_dir, 'school_data.csv')))
            self.assertFalse(
                os.path.isfile(os.path.join(out_dir, 'citywide.csv')))

            def fake_soft_404(url, output_folder, **kwargs):
                with open(os.path.join(output_folder, 'dl.zip'), 'w') as f:
                    f.write('<html>404</html>')
                return True

            with mock.patch.object(download,
                                   'download_file',
                                   side_effect=fake_soft_404):
                with self.assertRaises(RuntimeError):
                    download.download_and_organize_zip_files([zip_url], out_dir)

            def fake_empty_zip(url, output_folder, **kwargs):
                with zipfile.ZipFile(os.path.join(output_folder, 'dl.zip'),
                                     'w'):
                    pass
                return True

            with mock.patch.object(download,
                                   'download_file',
                                   side_effect=fake_empty_zip):
                with self.assertRaises(RuntimeError):
                    download.download_and_organize_zip_files([zip_url], out_dir)


if __name__ == '__main__':
    unittest.main()
