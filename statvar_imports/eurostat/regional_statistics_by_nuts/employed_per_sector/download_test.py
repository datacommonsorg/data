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
"""Unit tests for download.py."""

import os
import sys
import tempfile
import unittest
from unittest import mock

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPT_DIR, '..', '..', '..', '..'))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from statvar_imports.eurostat.regional_statistics_by_nuts.employed_per_sector import download

_VALID_TSV = ('freq,unit,wstatus,nace_r2,geo\\TIME_PERIOD\t2024 \n'
              'A,THS,EMP,A,AT\t100.0 \n')


class DownloadTest(unittest.TestCase):

    def test_resolve_output_dir_relative(self):
        resolved = download.resolve_output_dir('artifacts/test_dir')
        self.assertEqual(resolved,
                         os.path.join(_SCRIPT_DIR, 'artifacts/test_dir'))

    def test_resolve_output_dir_absolute(self):
        self.assertEqual(download.resolve_output_dir('/tmp/abs_dir'),
                         '/tmp/abs_dir')

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_download_data_success(self, mock_download):
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = os.path.join(tmp_dir, 'nested', 'input_files')

            def _fake_download(url, output_file, timeout, retries, overwrite):
                del url, timeout, retries, overwrite
                extracted = output_file[:-3]
                with open(output_file, 'wb') as f:
                    f.write(b'fake-gzip-bytes')
                with open(extracted, 'w', encoding='utf-8') as f:
                    f.write(_VALID_TSV)
                return extracted

            mock_download.side_effect = _fake_download

            result = download.download_data(
                output_dir=out_dir,
                url=
                'https://example.test/nama_10r_3empers/?format=TSV&compressed=true',
                timeout_secs=30,
                retries=2,
            )

            expected_archive = os.path.join(out_dir, 'nama_10r_3empers.tsv.gz')
            expected_tsv = os.path.join(out_dir, 'nama_10r_3empers.tsv')
            self.assertEqual(result, expected_tsv)
            self.assertTrue(os.path.isfile(expected_archive))
            self.assertTrue(os.path.isfile(expected_tsv))
            with open(expected_tsv, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read(), _VALID_TSV)
            called_kwargs = mock_download.call_args.kwargs
            self.assertEqual(
                called_kwargs['url'],
                'https://example.test/nama_10r_3empers/?format=TSV&compressed=true',
            )
            self.assertTrue(called_kwargs['output_file'].startswith(
                os.path.join(out_dir, '.download_')))
            self.assertTrue(called_kwargs['output_file'].endswith(
                'nama_10r_3empers.tsv.gz'))
            self.assertEqual(called_kwargs['timeout'], 30)
            self.assertEqual(called_kwargs['retries'], 2)
            self.assertTrue(called_kwargs['overwrite'])

    @mock.patch.object(download.download_util,
                       'download_file_from_url',
                       return_value=None)
    def test_download_data_failure_raises(self, mock_download):
        del mock_download
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaisesRegex(RuntimeError, 'Failed to download'):
                download.download_data(
                    output_dir=tmp_dir,
                    url='https://example.test/fail',
                )

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_download_data_empty_extracted_raises(self, mock_download):
        with tempfile.TemporaryDirectory() as tmp_dir:

            def _fake_empty_tsv(url, output_file, timeout, retries, overwrite):
                del url, timeout, retries, overwrite
                extracted = output_file[:-3]
                with open(output_file, 'wb') as f:
                    f.write(b'fake-gzip-bytes')
                with open(extracted, 'wb') as f:
                    f.write(b'')
                return extracted

            mock_download.side_effect = _fake_empty_tsv
            with self.assertRaisesRegex(RuntimeError, 'missing or empty'):
                download.download_data(output_dir=tmp_dir)

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_download_data_missing_archive_raises(self, mock_download):
        with tempfile.TemporaryDirectory() as tmp_dir:

            def _fake_missing_gz(url, output_file, timeout, retries, overwrite):
                del url, timeout, retries, overwrite
                extracted = output_file[:-3]
                with open(extracted, 'w', encoding='utf-8') as f:
                    f.write(_VALID_TSV)
                return extracted

            mock_download.side_effect = _fake_missing_gz
            with self.assertRaisesRegex(RuntimeError, 'missing or empty'):
                download.download_data(output_dir=tmp_dir)

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_download_data_invalid_header_leaves_existing_intact(
            self, mock_download):
        with tempfile.TemporaryDirectory() as tmp_dir:
            existing_archive = os.path.join(tmp_dir, 'nama_10r_3empers.tsv.gz')
            existing_tsv = os.path.join(tmp_dir, 'nama_10r_3empers.tsv')
            with open(existing_archive, 'wb') as f:
                f.write(b'existing-gzip-bytes')
            with open(existing_tsv, 'w', encoding='utf-8') as f:
                f.write(_VALID_TSV)

            def _fake_html_error(url, output_file, timeout, retries, overwrite):
                del url, timeout, retries, overwrite
                extracted = output_file[:-3]
                with open(output_file, 'wb') as f:
                    f.write(b'fake-gzip-bytes')
                with open(extracted, 'w', encoding='utf-8') as f:
                    f.write('<html><body>404 Not Found</body></html>\n')
                return extracted

            mock_download.side_effect = _fake_html_error
            with self.assertRaisesRegex(RuntimeError, 'Unexpected TSV header'):
                download.download_data(output_dir=tmp_dir)

            # Existing outputs remain untouched and staging dir is cleaned up.
            with open(existing_archive, 'rb') as f:
                self.assertEqual(f.read(), b'existing-gzip-bytes')
            with open(existing_tsv, 'r', encoding='utf-8') as f:
                self.assertEqual(f.read(), _VALID_TSV)
            self.assertEqual(
                [p for p in os.listdir(tmp_dir) if p.startswith('.download_')],
                [],
            )

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_download_data_missing_tab_header_raises(self, mock_download):
        with tempfile.TemporaryDirectory() as tmp_dir:

            def _fake_no_tab_header(url, output_file, timeout, retries,
                                    overwrite):
                del url, timeout, retries, overwrite
                extracted = output_file[:-3]
                with open(output_file, 'wb') as f:
                    f.write(b'fake-gzip-bytes')
                with open(extracted, 'w', encoding='utf-8') as f:
                    f.write('freq,unit,wstatus,nace_r2,geo,2024\n'
                            'A,THS,EMP,A,AT,100.0\n')
                return extracted

            mock_download.side_effect = _fake_no_tab_header
            with self.assertRaisesRegex(RuntimeError, 'Unexpected TSV header'):
                download.download_data(output_dir=tmp_dir)

    @mock.patch.object(download.download_util, 'download_file_from_url')
    def test_download_data_header_only_raises(self, mock_download):
        with tempfile.TemporaryDirectory() as tmp_dir:

            def _fake_header_only(url, output_file, timeout, retries,
                                  overwrite):
                del url, timeout, retries, overwrite
                extracted = output_file[:-3]
                with open(output_file, 'wb') as f:
                    f.write(b'fake-gzip-bytes')
                with open(extracted, 'w', encoding='utf-8') as f:
                    f.write(
                        'freq,unit,wstatus,nace_r2,geo\\TIME_PERIOD\t2024\n')
                return extracted

            mock_download.side_effect = _fake_header_only
            with self.assertRaisesRegex(RuntimeError, 'no data rows'):
                download.download_data(output_dir=tmp_dir)


if __name__ == '__main__':
    unittest.main()
