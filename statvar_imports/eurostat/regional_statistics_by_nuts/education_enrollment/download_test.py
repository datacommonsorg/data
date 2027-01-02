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
"""Unit tests for Eurostat regional education enrollment download script."""

import gzip
import os
import tempfile
import unittest
from unittest import mock

from statvar_imports.eurostat.regional_statistics_by_nuts.education_enrollment import download


class DownloadTest(unittest.TestCase):
    """Tests for download.py."""

    def test_download_data_success_atomic_write(self):
        tsv_text = ('freq,unit,sex,age,geo\\TIME_PERIOD\t2023 \t2024 \n'
                    'A,PC,F,Y18-64,AT\t23.1 \t24.0 \n')
        gz_bytes = gzip.compress(tsv_text.encode('utf-8'))

        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=gz_bytes) as mock_req:
                gz_path, tsv_path = download.download_data(
                    output_folder=tmp_dir,
                    url='https://example.com/trng_lfse_04.tsv.gz',
                    timeout=30,
                    retries=2,
                    retry_secs=1,
                )

            mock_req.assert_called_once_with(
                url='https://example.com/trng_lfse_04.tsv.gz',
                method='GET',
                output='bytes',
                timeout=30,
                retries=2,
                retry_secs=1,
            )
            self.assertEqual(gz_path,
                             os.path.join(tmp_dir, 'trng_lfse_04.tsv.gz'))
            self.assertEqual(tsv_path, os.path.join(tmp_dir,
                                                    'trng_lfse_04.tsv'))
            with open(gz_path, 'rb') as f:
                self.assertEqual(f.read(), gz_bytes)
            with open(tsv_path, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read(), tsv_text)
            self.assertEqual(
                sorted(os.listdir(tmp_dir)),
                ['trng_lfse_04.tsv', 'trng_lfse_04.tsv.gz'],
            )

    def test_download_data_returns_none_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=None):
                with self.assertRaisesRegex(RuntimeError, 'returned None'):
                    download.download_data(output_folder=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_data_non_gzip_soft_404_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=b'<html>Not Found</html>'):
                with self.assertRaisesRegex(RuntimeError, 'non-gzip response'):
                    download.download_data(output_folder=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_data_corrupt_gzip_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=b'\x1f\x8bbad-gzip-data'):
                with self.assertRaisesRegex(RuntimeError,
                                            'Failed to decompress'):
                    download.download_data(output_folder=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_data_html_inside_gzip_raises(self):
        html_gz = gzip.compress(b'<!DOCTYPE html><html>Error</html>\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=html_gz):
                with self.assertRaisesRegex(RuntimeError, 'HTML error page'):
                    download.download_data(output_folder=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_data_invalid_header_raises(self):
        bad_tsv_gz = gzip.compress(b'col1\tcol2\nval1\tval2\n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=bad_tsv_gz):
                with self.assertRaisesRegex(RuntimeError,
                                            'Unexpected TSV header'):
                    download.download_data(output_folder=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_data_header_only_raises(self):
        header_only_gz = gzip.compress(
            b'freq,unit,sex,age,geo\\TIME_PERIOD\t2024 \n')
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   return_value=header_only_gz):
                with self.assertRaisesRegex(RuntimeError,
                                            'fewer than 2 non-empty'):
                    download.download_data(output_folder=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])

    def test_download_data_request_exception_propagates(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with mock.patch.object(download.download_util,
                                   'request_url',
                                   side_effect=OSError('connection reset')):
                with self.assertRaisesRegex(OSError, 'connection reset'):
                    download.download_data(output_folder=tmp_dir)
            self.assertEqual(os.listdir(tmp_dir), [])


if __name__ == '__main__':
    unittest.main()
